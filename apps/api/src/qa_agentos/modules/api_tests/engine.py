"""The test engine of API test agents: plans from an API description, runs in the HTTP runner."""

from __future__ import annotations

import json
import uuid
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Protocol, Sequence, Set, Tuple

from pydantic import ValidationError
from qa_agentos.core.agent_kinds import API_TEST, SAVED_PLAN_INPUT, SUITE_INPUT
from qa_agentos.core.config import Settings
from qa_agentos.core.errors import NotFoundError
from qa_agentos.execution_contracts import Engine, ExecutionRequest, TestPlan
from qa_agentos.execution_contracts.base import canonical_json
from qa_agentos.execution_contracts.policy import SAFE_METHODS
from qa_agentos.execution_contracts.request import MAX_CASES, MAX_PLAN_BYTES
from qa_agentos.models.domain import TestSuite
from qa_agentos.modules.api_specs.openapi import RESERVED_HEADERS, ApiDescription, Operation
from qa_agentos.modules.api_specs.service import ApiSpecsService
from qa_agentos.modules.api_tests.logins import Logins, auth_problems, choose_base_url, find_logins
from qa_agentos.modules.api_tests.model_plan import MAX_MODEL_CASES, MODEL_PLAN_SCHEMA, model_cases
from qa_agentos.modules.api_tests.routine import RoutineCase, routine_cases
from qa_agentos.modules.api_tests.values import Values, adapt, used_schemas
from qa_agentos.runner.http_plan import (
    FORMAT_VERSION,
    Case,
    ExpectedResponse,
    HttpPlan,
    OperationInfo,
)
from qa_agentos.runtime.testruns import BoundRun, EngineInputError, ExecutionOutput, PlanRejectedError, TestTarget
from qa_agentos.runtime.testruns.approval import one_line
from qa_agentos.runtime.testruns.runner_client import RunnerClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

SPEC_INPUT = "api_spec_id"
#: Longest description of the operations for the model, in characters.
MAX_PROMPT = 120_000
#: Below the contract's limit, because the size is measured a little differently there.
_MAX_BODY = MAX_PLAN_BYTES - 50_000
_MAX_DESCRIPTION = 480


class Runner(Protocol):
    async def execute(self, request: ExecutionRequest) -> ExecutionOutput: ...


def test_engines(settings: Settings) -> Dict[str, "ApiTestEngine"]:
    """The engines of a production worker, by agent kind."""
    return {API_TEST: ApiTestEngine(RunnerClient.from_settings(settings))}


test_engines.__test__ = False  # type: ignore[attr-defined]  # not a pytest function


class _HttpEngine(ABC):
    __test__: ClassVar[bool] = False
    engine = Engine.HTTP

    def __init__(self, runner: Runner) -> None:
        self._runner = runner

    @property
    def plan_schema(self) -> Dict[str, Any]:
        return MODEL_PLAN_SCHEMA

    def planning_input(self, input_payload: Mapping[str, Any], target: TestTarget) -> Mapping[str, Any]:
        return input_payload

    @abstractmethod
    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan: ...

    async def bind(self, session: AsyncSession, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> BoundRun:
        return BoundRun(self, input_payload)

    def describe_case(self, plan: TestPlan, case_id: str) -> str:
        cases: Any = plan.body["cases"]
        return describe_case(next(case for case in cases if case["id"] == case_id))

    async def execute(self, request: ExecutionRequest) -> ExecutionOutput:
        return await self._runner.execute(request)


class ApiTestEngine(_HttpEngine):
    """What workers are given. ``bind`` turns it into an engine for one run."""

    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
        raise RuntimeError("bind the engine to a run first")

    async def bind(self, session: AsyncSession, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> BoundRun:
        if input_payload.get(SUITE_INPUT) is not None:
            suite_id = _id(input_payload, SUITE_INPUT)
            # Columns, not the entity: its plan is only loaded on request.
            row = (
                await session.execute(
                    select(TestSuite.plan, TestSuite.engine).where(TestSuite.id == suite_id, TestSuite.project_id == project_id)
                )
            ).one_or_none()
            if row is None or row.engine != Engine.HTTP.value:
                raise EngineInputError("TEST_SUITE_NOT_FOUND", f"API test suite {suite_id} does not exist in this project.")
            return BoundRun(SavedPlanEngine(self._runner, input_payload), {**input_payload, SAVED_PLAN_INPUT: row.plan["body"]})
        spec_id = _id(input_payload, SPEC_INPUT)
        try:
            api = await ApiSpecsService.load(session, project_id, spec_id)
        except NotFoundError:
            raise EngineInputError("API_SPEC_NOT_FOUND", f"API description {spec_id} does not exist in this project.") from None
        return BoundRun(PlanningEngine(self._runner, api, input_payload), input_payload)


def _id(payload: Mapping[str, Any], name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(payload[name]))
    except (KeyError, ValueError):
        raise EngineInputError("INPUT_INVALID", f"The run's input needs a valid '{name}'.") from None


class PlanningEngine(_HttpEngine):
    """Plans from one version of an API description: routine cases by code, the others by the model."""

    def __init__(self, runner: Runner, api: ApiDescription, input_payload: Mapping[str, Any]) -> None:
        super().__init__(runner)
        self._input = input_payload
        wanted = input_payload.get("operations") or []
        if unknown := sorted(set(wanted) - {o.operation_id for o in api.operations}):
            raise EngineInputError("OPERATION_NOT_FOUND", f"The API description has no operation {', '.join(unknown)[:300]}.")
        self._api = api.model_copy(update={"operations": [o for o in api.operations if not wanted or o.operation_id in wanted]})
        self._values = Values(api.schemas)
        self._response_schemas = {name: adapt(schema, "response") for name, schema in api.schemas.items()}
        self._routine: Optional[Tuple[str, List[RoutineCase], List[str]]] = None

    def _setup(self, target: TestTarget) -> Tuple[str, Logins]:
        base_url = choose_base_url(target, self._api.servers, self._input.get("base_url"))
        logins = find_logins(self._api, target, base_url, self._input.get("credentials") or {}, self._input.get("token_url"))
        if problems := auth_problems(logins.auth, target, base_url):
            raise EngineInputError("LOGIN_NOT_POSSIBLE", problems[0])
        return base_url, logins

    def _routine_cases(self, target: TestTarget, logins: Logins) -> Tuple[List[RoutineCase], List[str]]:
        key = canonical_json(target.model_dump(mode="json"))
        if self._routine is None or self._routine[0] != key:
            self._routine = (key, *routine_cases(self._api.operations, target.policy, logins, self._values))
        return self._routine[1], self._routine[2]

    def planning_input(self, input_payload: Mapping[str, Any], target: TestTarget) -> Mapping[str, Any]:
        base_url, logins = self._setup(target)
        usable = [o for o in self._api.operations if target.policy.allows_method(o.method) and logins.default(o) is not None and not o.unsupported]
        result: Dict[str, Any] = {
            "api": {"title": self._api.title, "version": self._api.api_version},
            "instructions": input_payload.get("instructions") or "",
            "max_cases": MAX_MODEL_CASES,
        }
        for level in range(3):
            described = [_for_model(operation, logins, level) for operation in usable]
            schemas = {name: _shorten(schema, level) for name, schema in used_schemas(self._api.schemas, described).items()}
            complete = {**result, "operations": described, "schemas": schemas}
            if len(json.dumps(complete, indent=2)) <= MAX_PROMPT:
                return complete
        raise EngineInputError("API_TOO_LARGE", "The API is too large for one run. Choose some of its 'operations'.")

    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
        try:
            base_url, logins = self._setup(target)
        except EngineInputError as exc:
            raise PlanRejectedError([str(exc)]) from None
        written, problems = model_cases(document, self._api.operations, target.policy, logins, self._values)
        if problems:
            raise PlanRejectedError(problems)
        routine, notes = self._routine_cases(target, logins)
        notes = [*self._api.warnings, *notes]
        kept = sorted(sorted(range(len(routine)), key=lambda i: (routine[i].rank, i))[: MAX_CASES - len(written)])
        with_schemas = True
        while True:
            chosen = [routine[i].case for i in kept]
            left_out = len(routine) - len(kept)
            extra = [f"{left_out} routine case(s) were left out because there are too many."] if left_out else []
            extra += [] if with_schemas else ["Response bodies are not compared with the description, because it is too large."]
            if not chosen and not written:
                raise PlanRejectedError(["There is nothing to test. " + " ".join(notes[-3:])])
            plan = self._assemble(base_url, logins, [*_without_deletes(chosen), *written, *_deletes(chosen)], [*notes[:190], *extra], with_schemas)
            size = len(canonical_json(plan.model_dump(mode="json")))
            if size <= _MAX_BODY:
                break
            if with_schemas:
                with_schemas = False
            elif len(kept) > 1:
                order = sorted(kept, key=lambda i: (routine[i].rank, i))
                kept = sorted(order[: len(order) // 2])
            else:
                raise PlanRejectedError(["The plan is too large. Write fewer or smaller cases."])
        return _checked(plan, target)

    def _assemble(
        self, base_url: str, logins: Logins, cases: Sequence[Case], notes: Sequence[str], with_schemas: bool
    ) -> HttpPlan:
        steps = [step for case in cases for step in case.steps]
        operations: Dict[str, OperationInfo] = {}
        used: List[Any] = []
        for operation in self._api.operations:
            if all(step.operation != operation.operation_id for step in steps):
                continue
            responses: Dict[str, ExpectedResponse] = {}
            for response in operation.responses:
                schema = adapt(response.json_schema, "response") if response.has_schema and with_schemas else None
                used.append(schema)
                responses[response.status] = ExpectedResponse(json_schema=_bare(schema))
            operations[operation.operation_id] = OperationInfo(responses=responses)
        names: Set[str] = {name for step in steps for name in step.auth}
        return HttpPlan(
            base_url=base_url,
            auth={name: logins.auth[name] for name in sorted(names)},
            operations=operations,
            schemas={name: _bare(schema) for name, schema in used_schemas(self._response_schemas, used).items()},
            cases=tuple(cases),
            notes=tuple(notes),
        )


class SavedPlanEngine(_HttpEngine):
    """Runs a saved plan again, on the same or another target. Only the address and the logins can change."""

    def __init__(self, runner: Runner, input_payload: Mapping[str, Any]) -> None:
        super().__init__(runner)
        self._input = input_payload

    @property
    def plan_schema(self) -> Dict[str, Any]:
        return {"type": "object"}  # ``HttpPlan`` checks it

    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
        plan = HttpPlan.model_validate(document)
        try:
            base_url = choose_base_url(target, [plan.base_url], self._input.get("base_url"))
        except EngineInputError as exc:
            raise PlanRejectedError([str(exc)]) from None
        chosen = self._input.get("credentials") or {}
        if unknown := sorted(set(chosen) - set(plan.auth)):
            raise PlanRejectedError([f"The suite has no login method named {', '.join(unknown)[:200]}."])
        token_url = self._input.get("token_url")
        auth = {
            name: login.model_copy(
                update={
                    **({"credential": chosen[name]} if name in chosen else {}),
                    **({"token_url": token_url} if token_url and login.token_url else {}),
                }
            )
            for name, login in plan.auth.items()
        }
        return _checked(HttpPlan.model_validate({**plan.model_dump(mode="json"), "base_url": base_url, "auth": {k: a.model_dump() for k, a in auth.items()}}), target)


def _checked(plan: HttpPlan, target: TestTarget) -> TestPlan:
    """The plan for the runner, if the target allows all of it. Raises :class:`PlanRejectedError`."""
    problems: List[str] = []
    if not target.policy.allows_url(plan.base_url):
        problems.append(f"The address {plan.base_url} is not allowed by the target.")
    problems += auth_problems(plan.auth, target, plan.base_url)
    keys = {auth.name.lower() for auth in plan.auth.values() if auth.name}
    for case in plan.cases:
        for step in case.steps:
            if not target.policy.allows_method(step.method):
                problems.append(f"Case {case.id}: the target does not allow the method {step.method}.")
            if forbidden := [name for name in step.headers if name.lower() in RESERVED_HEADERS | keys]:
                problems.append(f"Case {case.id}: the header {forbidden[0][:100]} cannot be set by a plan.")
        if len(one_line(_requests(case.model_dump(mode="json")))) > _MAX_DESCRIPTION:
            problems.append(f"Case {case.id}: its requests are too long to be shown for approval.")
    if problems:
        raise PlanRejectedError(problems[:30])
    try:
        return TestPlan(
            format_version=FORMAT_VERSION, case_ids=tuple(case.id for case in plan.cases), body=plan.model_dump(mode="json")
        )
    except ValidationError as exc:
        raise PlanRejectedError([error["msg"] for error in exc.errors(include_input=False)]) from None


def _requests(case: Mapping[str, Any]) -> str:
    return ", then ".join(f"{step['method']} {step['path']}" for step in case["steps"])


def describe_case(case: Mapping[str, Any]) -> str:
    """One line about a case of an ``HttpPlan``. The requests first: a long line is cut at its end."""
    text = _requests(case)
    if len(text) > _MAX_DESCRIPTION // 2:
        safe = {method.value for method in SAFE_METHODS}
        text = _requests({"steps": [s for s in case["steps"] if s["method"] not in safe]}) or text
    # The title of a routine case starts with its request, which is already there.
    title = case["title"].partition(": ")[2] if case["origin"] == "routine" else case["title"]
    return f"{text} ({title})"


def _deletes(cases: Sequence[Case]) -> List[Case]:
    """Run last: the other cases may need what they delete."""
    return [case for case in cases if case.steps[0].method == "DELETE"]


def _without_deletes(cases: Sequence[Case]) -> List[Case]:
    return [case for case in cases if case.steps[0].method != "DELETE"]


def _bare(schema: Any) -> Any:
    """Without what validation does not need."""
    if isinstance(schema, list):
        return [_bare(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: {name: _bare(item) for name, item in value.items()}
        if key in ("properties", "patternProperties", "dependentSchemas") and isinstance(value, dict)
        else value
        if key in ("enum", "const")
        else _bare(value)
        for key, value in schema.items()
        if key not in ("description", "examples", "default", "readOnly", "writeOnly", "format")
    }


def _shorten(schema: Any, level: int) -> Any:
    return schema if level == 0 else _bare(schema)


def _for_model(operation: Operation, logins: Logins, level: int) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "id": operation.operation_id,
        "request": f"{operation.method} {operation.path}",
        "summary": operation.summary,
        "login": "needed" if logins.needed(operation) else "not needed",
        "credentials": logins.usable_credentials(operation),
        "parameters": [
            {"name": p.name, "in": p.location, "required": p.required, "schema": _shorten(p.json_schema, level), **({"examples": p.examples[:1]} if p.examples else {})}
            for p in operation.parameters
        ],
        "body": None
        if operation.body is None
        else {
            "required": operation.body.required,
            "schema": _shorten(operation.body.json_schema, level),
            **({"example": operation.body.examples[0]} if operation.body.examples and level == 0 else {}),
        },
        "responses": {
            r.status: _shorten(r.json_schema, level) if r.has_schema and level < 2 else None for r in operation.responses
        },
    }
    if operation.description and level < 2:
        result["description"] = operation.description
    return result
