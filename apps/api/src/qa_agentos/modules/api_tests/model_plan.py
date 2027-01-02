"""The plan that the model writes: test cases that need an understanding of the API.

The model only names operations and values. Addresses, logins and everything that is sent are put together
by code, and every mistake is reported back in words the model can act on.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from pydantic import ValidationError
from qa_agentos.execution_contracts import TargetPolicy
from qa_agentos.modules.api_specs.openapi import Operation
from qa_agentos.modules.api_tests.logins import Logins
from qa_agentos.modules.api_tests.routine import Draft
from qa_agentos.modules.api_tests.values import Values
from qa_agentos.runner.http_plan import MAX_STEPS, UNIQUE, Case, Check, Step, parse_path, variables_in

MAX_MODEL_CASES = 20
MAX_PROBLEMS = 30
_OPERATORS = ["equals", "not_equals", "exists", "absent", "contains", "at_least", "at_most", "length"]


def _object(**properties: Any) -> Dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


def _list(items: Dict[str, Any], most: int, **more: Any) -> Dict[str, Any]:
    return {"type": "array", "maxItems": most, "items": items, **more}


#: Values are JSON text: providers that enforce a schema cannot express "any JSON value".
MODEL_PLAN_SCHEMA: Dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "ApiTestPlan",
    **_object(
        cases=_list(
            _object(
                title={"type": "string", "description": "What the case proves, in one short sentence."},
                steps=_list(
                    _object(
                        operation_id={"type": "string", "description": "Id of an operation in the input."},
                        login={"type": "string", "description": "'default', 'none', or the name of a credential listed for the operation."},
                        parameters=_list(
                            _object(name={"type": "string"}, value={"type": "string"}), 30,
                            description="Path, query and header parameters, as text.",
                        ),
                        body_json={"type": ["string", "null"], "description": "The request body as JSON text, or null."},
                        expected_status={"type": "integer"},
                        checks=_list(
                            _object(
                                path={"type": "string", "description": "JSON path in the response, e.g. $.items[0].id"},
                                op={"type": "string", "enum": _OPERATORS},
                                value_json={"type": ["string", "null"], "description": "Expected value as JSON text; null for exists and absent."},
                            ),
                            20,
                        ),
                        save=_list(
                            _object(name={"type": "string"}, path={"type": "string"}), 10,
                            description="Response values that later steps use as {{name}}.",
                        ),
                    ),
                    MAX_STEPS,
                    minItems=1,
                ),
            ),
            MAX_MODEL_CASES,
        )
    ),
}  # fmt: skip


class _Problems:
    def __init__(self) -> None:
        self.items: List[str] = []

    def add(self, place: str, message: str) -> None:
        if len(self.items) < MAX_PROBLEMS:
            self.items.append(f"{place}: {message}"[:600])


def model_cases(
    document: Mapping[str, Any],
    operations: Sequence[Operation],
    policy: TargetPolicy,
    logins: Logins,
    values: Values,
) -> Tuple[List[Case], List[str]]:
    """The cases of a document that matches ``MODEL_PLAN_SCHEMA``, and everything that is wrong with it."""
    problems = _Problems()
    known = {operation.operation_id: operation for operation in operations}
    cases: List[Case] = []
    for number, source in enumerate(document["cases"], 1):
        steps: List[Step] = []
        saved: Set[str] = {UNIQUE}
        created: Set[str] = set()
        before = len(problems.items)
        for index, entry in enumerate(source["steps"], 1):
            place = f"case {number}, step {index}"
            operation = known.get(entry["operation_id"])
            if operation is None:
                problems.add(place, f"there is no operation '{entry['operation_id'][:100]}' in the input")
                continue
            step = _step(entry, operation, place, saved, created, policy, logins, values, problems)
            if step is not None:
                steps.append(step)
            names = {item["name"] for item in entry["save"]}
            saved |= names
            # A PUT to an address that the case did not make up changes something that was already there.
            own_address = step is not None and (created | {UNIQUE}) & set(variables_in([step.path]))
            creates = operation.method == "POST" or (operation.method == "PUT" and own_address)
            created = created | names if creates else created - names
        if len(problems.items) == before and steps:
            title = " ".join(source["title"].split())[:300] or f"Case {number}"
            cases.append(Case(id=f"model-{number:02d}", title=title, origin="model", steps=tuple(steps)))
    return cases, problems.items


def _step(
    entry: Mapping[str, Any], operation: Operation, place: str, saved: Set[str], created: Set[str],
    policy: TargetPolicy, logins: Logins, values: Values, problems: _Problems,
) -> Optional[Step]:  # fmt: skip
    before = len(problems.items)
    if not policy.allows_method(operation.method):
        problems.add(place, f"the target does not allow the method {operation.method}")
    if operation.unsupported:
        problems.add(place, f"operation '{operation.operation_id}' cannot be used: {operation.unsupported[0]}")
    draft = Draft(operation, _parameters(entry, operation, place, problems))
    body = _body(entry, operation, place, values, problems)
    if body is not None:
        draft = Draft(operation, draft.values, body=body[0], has_body=True)
    login = _login(entry["login"], operation, place, logins, problems)
    status = _status(entry["expected_status"], operation, place, problems)
    checks = _checks(entry["checks"], place, problems)
    used = variables_in([draft.body, [*draft.values.values()], [check.value for check in checks]])
    for name in sorted(set(used) - saved):
        problems.add(place, f"{{{{{name}}}}} is used but no earlier step saves it")
    in_path = variables_in([value for (_, location), value in draft.values.items() if location == "path"])
    if operation.method == "DELETE" and status < "4" and not created & set(in_path):
        problems.add(place, "a case may only delete what it created: save the id in an earlier POST or PUT step and use it in the path")
    if len(problems.items) > before:
        return None
    try:
        return Step(
            **draft.request(), auth=login or (), status=(status,), checks=tuple(checks),
            save={item["name"]: item["path"] for item in entry["save"]},
        )  # fmt: skip
    except (ValidationError, ValueError) as exc:
        details = exc.errors(include_input=False) if isinstance(exc, ValidationError) else [{"loc": (), "msg": str(exc)}]
        for detail in details[:3]:
            problems.add(place, f"{'/'.join(map(str, detail['loc']))} {detail['msg']}".strip())
        return None


def _parameters(entry: Mapping[str, Any], operation: Operation, place: str, problems: _Problems) -> Dict[Tuple[str, str], Any]:
    found: Dict[Tuple[str, str], Any] = {}
    by_name: Dict[str, List[str]] = {}
    for parameter in operation.parameters:
        by_name.setdefault(parameter.name, []).append(parameter.location)
    for item in entry["parameters"]:
        name = item["name"]
        if name not in by_name:
            problems.add(place, f"operation '{operation.operation_id}' has no parameter '{name[:100]}'")
            continue
        for location in by_name[name]:
            found[(name, location)] = item["value"]
    for parameter in operation.path_parameters:
        if found.get((parameter.name, "path"), "") in ("", ".", ".."):
            problems.add(place, f"the path parameter '{parameter.name}' needs a value")
    return found


def _body(
    entry: Mapping[str, Any], operation: Operation, place: str, values: Values, problems: _Problems
) -> Optional[Tuple[Any]]:
    text = entry["body_json"]
    if text is None:
        return None
    if operation.body is None:
        problems.add(place, f"operation '{operation.operation_id}' has no request body; body_json must be null")
        return None
    try:
        body = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        problems.add(place, "body_json is not valid JSON")
        return None
    if entry["expected_status"] < 400:
        for problem in values.problems(operation.body.json_schema, body)[:3]:
            problems.add(place, f"a successful request needs a valid body, but {problem}")
    return (body,)


def _no_constant(name: str) -> None:
    raise ValueError(name)


def _login(
    wanted: str, operation: Operation, place: str, logins: Logins, problems: _Problems
) -> Optional[Tuple[str, ...]]:
    if wanted == "none":
        return ()
    if wanted in ("default", ""):
        login = logins.default(operation)
        if login is None:
            problems.add(place, f"there is no credential for operation '{operation.operation_id}'; do not use it")
        return login
    login = logins.with_credential(operation, wanted)
    if login is None:
        usable = ", ".join(logins.usable_credentials(operation)) or "none"
        problems.add(place, f"'{wanted[:100]}' is not a credential for operation '{operation.operation_id}' (usable: {usable})")
    return login


def _status(status: int, operation: Operation, place: str, problems: _Problems) -> str:
    group = f"{status // 100}XX"
    described = [response.status for response in operation.responses]
    if not 100 <= status <= 599:
        problems.add(place, f"{status} is not an HTTP status")
    elif not described or str(status) in described:
        return str(status)
    elif group in described or "default" in described:
        return group
    else:
        problems.add(place, f"the description has no status {status} for '{operation.operation_id}' (described: {', '.join(described)})")
    return "200"


def _checks(entries: Sequence[Mapping[str, Any]], place: str, problems: _Problems) -> List[Check]:
    checks: List[Check] = []
    for entry in entries:
        value: Any = None
        if entry["op"] not in ("exists", "absent"):
            if entry["value_json"] is None:
                problems.add(place, f"the check of {entry['path'][:100]} needs a value_json")
                continue
            try:
                value = json.loads(entry["value_json"], parse_constant=_no_constant)
            except (ValueError, RecursionError):
                value = entry["value_json"]  # plain text without quotes
        try:
            parse_path(entry["path"])
            checks.append(Check(path=entry["path"], op=entry["op"], value=value))
        except ValidationError:
            problems.add(place, f"the check of {entry['path'][:100]} is not valid")
        except ValueError as exc:
            problems.add(place, str(exc))
    return checks
