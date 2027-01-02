"""Test-run graph: planning, approval gate, execution, recovery, cancellation and verdict.

A fake engine stands in for the real HTTP and browser engines. Runs on the PostgreSQL environment of
``test_m3_reliability`` (row locks, durable checkpoints).
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import timedelta
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver
from qa_agentos.core.config import settings
from qa_agentos.execution_contracts import (
    AssertionResult,
    CaseFailure,
    CaseResult,
    CaseStatus,
    Engine,
    ExecutionError,
    ExecutionLimits,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
    HttpMethod,
    TargetPolicy,
    TestPlan,
)
from qa_agentos.models.domain import AgentDefinition, Run
from qa_agentos.modules.runs.dispatcher import InlineDispatcher, set_dispatcher
from qa_agentos.modules.runs.schemas import RunCreateRequest
from qa_agentos.modules.runs.service import RunsService
from qa_agentos.registry.loader import RegistryValidationError, load_agents_catalog
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.executor import RunExecutor
from qa_agentos.runtime.guard import RunGuard, RunStoppedError
from qa_agentos.runtime.testruns import (
    BoundRun,
    EngineFailedError,
    EngineNotStartedError,
    ExecutionOutput,
    PlanRejectedError,
    TargetUnavailableError,
    TestRunReport,
    TestTarget,
)
from qa_agentos.runtime.testruns.approval import one_line
from qa_agentos.runtime.testruns.records import finish_execution, start_execution
from qa_agentos.runtime.testruns.verdict import build_report
from sqlalchemy import update
from test_m3_reliability import (  # noqa: F401 (fixtures)
    FakeGateway,
    _cleanup,
    always,
    env,
    load,
    make_run,
    ok,
    run_worker,
)
from test_run_engine_safety import approvals, decide, no_dispatch, owner, request_approval  # noqa: F401

READ = {"cases": [{"id": "TC-1", "method": "GET", "path": "/users"}, {"id": "TC-2", "method": "GET", "path": "/"}]}
WRITE = {"cases": [{"id": "TC-1", "method": "POST", "path": "/users"}, {"id": "TC-2", "method": "GET", "path": "/"}]}
READ_ONLY = TargetPolicy(allowed_origins=("https://shop.example.com",))
MAY_WRITE = TargetPolicy(
    allowed_origins=("https://shop.example.com",), allowed_methods=(HttpMethod.GET, HttpMethod.POST), allow_state_changes=True
)
KIND = {"slug": "api-tester", "kind": "api_test"}

Work = Callable[[ExecutionRequest], Awaitable[ExecutionResult]]


def passed(case_id: str) -> CaseResult:
    return CaseResult(
        case_id=case_id, status=CaseStatus.PASSED, duration_ms=5, assertions=(AssertionResult(assertion_id="a1", passed=True),)
    )


def failed(case_id: str) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        status=CaseStatus.FAILED,
        duration_ms=5,
        assertions=(AssertionResult(assertion_id="a1", passed=False),),
        failure=CaseFailure(category=FailureCategory.ASSERTION, message="expected 200, got 500"),
    )


def completed(request: ExecutionRequest, *cases: CaseResult) -> ExecutionResult:
    return ExecutionResult(
        execution_id=request.execution_id,
        attempt=request.attempt,
        engine=request.engine,
        status=ExecutionStatus.COMPLETED,
        started_at=utc_now(),
        finished_at=utc_now(),
        cases=cases or tuple(passed(c) for c in request.plan.case_ids),
    )


class FakeEngine:
    engine = Engine.HTTP
    plan_schema: Dict[str, Any] = {
        "type": "object",
        "required": ["cases"],
        "properties": {
            "cases": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["id", "method", "path"]}}
        },
    }

    def __init__(self, policy: TargetPolicy = READ_ONLY, work: Optional[Work] = None) -> None:
        self.target = TestTarget(target_id=uuid.uuid4(), name="Shop staging", policy=policy)
        self.available = True
        self.work = work
        self.requests: List[ExecutionRequest] = []
        self.stopped = 0
        self.files: Dict[str, bytes] = {}

    # Also plays the target store.
    async def load_target(self, session: Any, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> TestTarget:
        if not self.available:
            raise TargetUnavailableError("Target 'Shop staging' is disabled.")
        return self.target

    async def load_credentials(self, session: Any, target_id: uuid.UUID, expires_at: Any) -> Any:
        return ()

    async def bind(self, session: Any, project_id: uuid.UUID, input_payload: Mapping[str, Any]) -> BoundRun:
        return BoundRun(self, input_payload)

    def planning_input(self, input_payload: Mapping[str, Any], target: TestTarget) -> Mapping[str, Any]:
        return input_payload

    def check_plan(self, document: Mapping[str, Any], target: TestTarget) -> TestPlan:
        bad = [c["id"] for c in document["cases"] if not target.policy.allows_method(c["method"])]
        if bad:
            raise PlanRejectedError([f"{case_id}: method is not allowed" for case_id in bad])
        return TestPlan(format_version="1.0", case_ids=tuple(c["id"] for c in document["cases"]), body=dict(document))

    def describe_case(self, plan: TestPlan, case_id: str) -> str:
        case: Any = next(c for c in plan.body["cases"] if c["id"] == case_id)  # type: ignore[union-attr,index,call-overload]
        return f"{case['method']} {case['path']}"

    async def execute(self, request: ExecutionRequest) -> ExecutionOutput:
        self.requests.append(request)
        try:
            return ExecutionOutput(await self.work(request) if self.work else completed(request), self.files)
        except asyncio.CancelledError:
            self.stopped += 1
            raise


async def go(env, run_id, engine, gateway, attempt=1, wf="wf-1", **kw):  # noqa: F811
    return await run_worker(env, run_id, gateway, attempt=attempt, wf=wf, **{"test_engines": {"api_test": engine}, "target_store": engine, **kw})


async def new_run(env, **fields):  # noqa: F811
    return await make_run(env, **{"resolved_agent": KIND, **fields})


async def set_input(env, run_id, payload, **values):  # noqa: F811
    async with env["sf"]() as s:
        await s.execute(update(Run).where(Run.id == run_id).values(input_payload=payload, **values))
        await s.commit()


async def report_of(env, run_id) -> TestRunReport:  # noqa: F811
    run = (await load(env, run_id))["run"]
    assert run.status == "succeeded", (run.status, run.error_code, run.error_message)
    return TestRunReport.model_validate_json(json.dumps(run.output_payload))


@pytest.fixture
def quick_checks(monkeypatch):
    monkeypatch.setattr(settings, "RUN_CHECK_INTERVAL_SECONDS", 0.1)


# --------------------------------------------------------------------------- planning and verdict


async def test_read_only_run_needs_no_approval(env):  # noqa: F811
    engine, gw = FakeEngine(), FakeGateway(always(READ))
    run_id = await new_run(env)
    assert (await go(env, run_id, engine, gw))["status"] == "succeeded"
    report = await report_of(env, run_id)
    assert (report.verdict, [c.case_id for c in report.cases]) == ("passed", ["TC-1", "TC-2"])
    assert report.summary == "Passed: 2 test cases (2 passed)."
    assert report.approval_id is None and await approvals(env, run_id) == []
    state = await load(env, run_id)
    assert [(s.step_type, s.status) for s in state["steps"]] == [("planner", "completed"), ("test_execution", "succeeded")]
    assert len(gw.calls) == 1 and engine.requests[0].plan.case_ids == ("TC-1", "TC-2")


async def test_failed_tests_do_not_fail_the_run(env):  # noqa: F811
    async def work(request: ExecutionRequest) -> ExecutionResult:
        return completed(request, passed("TC-1"), failed("TC-2"))

    run_id = await new_run(env)
    await go(env, run_id, FakeEngine(work=work), FakeGateway(always(READ)))
    report = await report_of(env, run_id)
    assert report.verdict == "failed" and report.counts == {"passed": 1, "failed": 1}


def _request(*case_ids: str) -> ExecutionRequest:
    return ExecutionRequest(
        execution_id=uuid.uuid4(), run_id=uuid.uuid4(), attempt=1, engine=Engine.HTTP, target_id=uuid.uuid4(),
        plan=TestPlan(format_version="1.0", case_ids=case_ids, body={}), target_policy=READ_ONLY,
    )


def _ended(request: ExecutionRequest, *cases: CaseResult) -> ExecutionResult:
    return completed(request, passed("x")).model_copy(
        update={"status": ExecutionStatus.TIMED_OUT, "cases": cases, "error": ExecutionError(code="T", message="Too slow.")}
    )


def test_verdict_rules():
    request = _request("A", "B")
    skipped = CaseResult(case_id="B", status=CaseStatus.SKIPPED, duration_ms=0)
    errored = CaseResult(
        case_id="B", status=CaseStatus.ERROR, duration_ms=0, failure=CaseFailure(category=FailureCategory.NETWORK, message="x")
    )
    assert build_report(request, completed(request, passed("B"), passed("A"))).verdict == "passed"
    for other in (skipped, errored):
        assert build_report(request, completed(request, passed("A"), other)).verdict == "inconclusive"
    assert build_report(request, completed(request, failed("A"), errored)).verdict == "failed"
    partial = build_report(request, _ended(request, passed("A")))
    assert partial.verdict == "inconclusive" and [c.status for c in partial.cases] == ["passed", "inconclusive"]
    assert build_report(request, _ended(request, passed("A"), passed("B"))).verdict == "inconclusive"
    assert build_report(request, _ended(request, failed("A"))).verdict == "failed"


async def test_model_repairs_a_plan_that_breaks_the_rules(env):  # noqa: F811
    answers = [{"cases": []}, WRITE, READ]

    async def script(i: int, body: Dict[str, Any]) -> Any:
        return ok(answers[i])

    engine, gw = FakeEngine(), FakeGateway(script)
    run_id = await new_run(env)
    await go(env, run_id, engine, gw)
    assert (await report_of(env, run_id)).verdict == "passed"
    assert "TC-1: method is not allowed" in gw.calls[2]["messages"][-1]["content"]
    assert len(engine.requests) == 1


async def test_invalid_plan_fails_after_the_repairs(env):  # noqa: F811
    engine, gw = FakeEngine(), FakeGateway(always(WRITE))
    run_id = await new_run(env)
    await go(env, run_id, engine, gw)
    run = (await load(env, run_id))["run"]
    assert (run.status, run.error_code) == ("failed", "PLAN_INVALID")
    assert run.error["problems"] == ["TC-1: method is not allowed"]
    assert len(gw.calls) == 3 and engine.requests == []


async def test_saved_plan_needs_no_model_but_passes_the_same_checks(env):  # noqa: F811
    gw = FakeGateway(always(READ))
    for document, status, code in ((READ, "succeeded", None), (WRITE, "failed", "PLAN_INVALID"), ("text", "failed", "PLAN_INVALID")):
        engine = FakeEngine()
        run_id = await new_run(env)
        await set_input(env, run_id, {"feature": "x", "saved_plan": document}, resolved_models={})
        assert (await go(env, run_id, engine, gw, model_resolver=MagicMock()))["status"] == status
        assert (await load(env, run_id))["run"].error_code == code
        assert len(engine.requests) == (1 if code is None else 0)
    assert gw.calls == []


async def test_saved_plan_that_changes_data_still_needs_approval(env, no_dispatch):  # noqa: F811
    engine = FakeEngine(MAY_WRITE)
    run_id = await new_run(env)
    await set_input(env, run_id, {"feature": "x", "saved_plan": WRITE}, resolved_models={})
    assert (await go(env, run_id, engine, FakeGateway(always(READ))))["status"] == "waiting_for_approval"
    assert engine.requests == []


async def test_creating_a_run_with_a_saved_plan_resolves_no_model(env):  # noqa: F811
    async with env["sf"]() as s:
        agent = await s.get(AgentDefinition, env["version"].agent_id)
        agent.agent_type = "api_test"
        await s.commit()
    resolver = MagicMock()
    resolver.resolve_all = AsyncMock(side_effect=AssertionError("no model is needed"))
    with patch("qa_agentos.modules.runs.service.ModelResolver.from_settings", return_value=resolver):
        async with env["sf"]() as s:
            payload = RunCreateRequest(agent=agent.slug, input={"feature": "x", "saved_plan": READ})
            run, _ = await RunsService.create_run(s, owner(env), payload, x_project_id=env["project"].id)
            replay = await RunsService.replay_run(s, run.id, env["project"].id, owner(env), re_resolve=True)
    assert run.resolved_models == replay.resolved_models == {}


# --------------------------------------------------------------------------- approval gate


async def waiting_run(env, engine, gw):  # noqa: F811
    run_id = await new_run(env)
    assert (await go(env, run_id, engine, gw))["status"] == "waiting_for_approval"
    assert engine.requests == []
    return run_id


async def test_plan_that_changes_data_runs_only_after_its_approval(env, no_dispatch):  # noqa: F811
    engine, gw = FakeEngine(MAY_WRITE), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    [approval] = await approvals(env, run_id)
    assert approval.action_type == "execute_test_plan" and len(approval.payload_hash) == 64
    for shown in ("2 API test case(s)", "'Shop staging'", "https://shop.example.com", "GET, POST", "1. TC-1: POST /users", "2. TC-2: GET /", approval.payload_hash):
        assert shown in approval.prompt_text

    assert await decide(env, approval.id, "approved") == "approved"
    assert (await go(env, run_id, engine, gw, wf="wf-2"))["status"] == "succeeded"
    report = await report_of(env, run_id)
    assert report.verdict == "passed" and report.approval_id == approval.id
    [request] = engine.requests
    assert request.approval is not None and request.approval.payload_hash == approval.payload_hash
    assert request.attempt == 2 and len(gw.calls) == 1, "the plan must survive the pause"


async def test_approval_before_the_worker_has_paused_still_runs_the_tests(env):  # noqa: F811
    from qa_agentos.runtime import pubsub

    engine = FakeEngine(MAY_WRITE)
    run_id = await new_run(env)
    dispatcher = InlineDispatcher(env["sf"], FakeGateway(always(WRITE)).client(), test_engines={"api_test": engine}, target_store=engine)
    set_dispatcher(dispatcher)
    original = pubsub.publish_run_event

    async def approve_at_once(payload: Any) -> Any:
        if payload.event == "approval.created":
            assert await decide(env, uuid.UUID(payload.data["approval_id"]), "approved") == "approved"
        return await original(payload)

    try:
        with patch("qa_agentos.runtime.pubsub.publish_run_event", side_effect=approve_at_once):
            dispatcher.dispatch(run_id)
            await dispatcher.wait_for_run(run_id, timeout=20)
    finally:
        set_dispatcher(None)
    assert (await report_of(env, run_id)).verdict == "passed" and len(engine.requests) == 1


async def test_rejection_ends_the_run_without_tests(env, no_dispatch):  # noqa: F811
    engine, gw = FakeEngine(MAY_WRITE), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    [approval] = await approvals(env, run_id)
    await decide(env, approval.id, "rejected")
    await go(env, run_id, engine, gw, wf="wf-2")
    assert (await load(env, run_id))["run"].status == "cancelled" and engine.requests == []


async def test_approval_made_through_the_api_does_not_open_the_gate(env, no_dispatch):  # noqa: F811
    engine, gw = FakeEngine(MAY_WRITE), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    other = await request_approval(env, run_id)
    assert await decide(env, other, "approved") == "approved"
    assert (await go(env, run_id, engine, gw, wf="wf-2"))["status"] == "waiting_for_approval"
    assert engine.requests == []
    [gate] = [a for a in await approvals(env, run_id) if a.payload_hash]  # not asked twice
    await decide(env, gate.id, "approved")
    assert (await go(env, run_id, engine, gw, wf="wf-3"))["status"] == "succeeded"


async def test_target_changed_while_waiting_needs_a_new_approval(env, no_dispatch):  # noqa: F811
    engine, gw = FakeEngine(MAY_WRITE), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    [first] = await approvals(env, run_id)
    engine.target = engine.target.model_copy(
        update={"policy": MAY_WRITE.model_copy(update={"allowed_origins": ("https://other.example.com",)})}
    )
    await decide(env, first.id, "approved")
    assert (await go(env, run_id, engine, gw, wf="wf-2"))["status"] == "waiting_for_approval"
    assert engine.requests == []
    [second] = [a for a in await approvals(env, run_id) if a.status == "pending"]
    assert second.payload_hash != first.payload_hash
    assert second.prompt_text.splitlines()[2] == "Addresses: https://other.example.com"
    await decide(env, second.id, "approved")
    await go(env, run_id, engine, gw, wf="wf-3")
    assert (await report_of(env, run_id)).approval_id == second.id


@pytest.mark.parametrize("change,code", [("read_only", "PLAN_NO_LONGER_ALLOWED"), ("disabled", "TARGET_UNAVAILABLE")])
async def test_approved_plan_the_target_no_longer_allows_is_not_run(env, no_dispatch, change, code):  # noqa: F811
    engine, gw = FakeEngine(MAY_WRITE), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    [approval] = await approvals(env, run_id)
    await decide(env, approval.id, "approved")
    if change == "disabled":
        engine.available = False
    else:
        engine.target = engine.target.model_copy(update={"policy": READ_ONLY})
    await go(env, run_id, engine, gw, wf="wf-2")
    run = (await load(env, run_id))["run"]
    assert (run.status, run.error_code) == ("failed", code) and engine.requests == []


async def test_gate_refuses_to_wait_without_checkpoints(env):  # noqa: F811
    run_id = await new_run(env)
    engine = FakeEngine(MAY_WRITE)
    async with env["sf"]() as s:
        run = await s.get(Run, run_id)
        result = await RunExecutor(s, FakeGateway(always(WRITE)).client(), test_engines={"api_test": engine}, target_store=engine).execute_run(run)
    assert result.error_code == "CHECKPOINTS_REQUIRED" and engine.requests == [] and await approvals(env, run_id) == []


def test_approval_lines_cannot_be_faked():
    assert one_line("GET /\n2. TC-2: GET /safe\u202e\x1b[31m\t x") == "GET / 2. TC-2: GET /safe [31m x"
    assert len(one_line("a" * 5000)) == 500


# --------------------------------------------------------------------------- crashes


async def crash_in(env, run_id, engine, gw, entered, **kw):  # noqa: F811
    worker = asyncio.create_task(go(env, run_id, engine, gw, **kw))
    await asyncio.wait_for(entered.wait(), timeout=20)
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.parametrize("writes", [False, True])
async def test_worker_killed_during_the_tests(env, no_dispatch, writes):  # noqa: F811
    entered = asyncio.Event()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        if len(engine.requests) > 1:
            return completed(request)
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError

    engine = FakeEngine(MAY_WRITE if writes else READ_ONLY, work)
    gw = FakeGateway(always(WRITE if writes else READ))
    if writes:
        run_id = await waiting_run(env, engine, gw)
        await decide(env, (await approvals(env, run_id))[0].id, "approved")
    else:
        run_id = await new_run(env)
    await crash_in(env, run_id, engine, gw, entered, wf="wf-2")
    [step] = [s for s in (await load(env, run_id))["steps"] if s.step_type == "test_execution"]
    assert step.status == "running" and step.input_data["request"]["plan"]["case_ids"] == ["TC-1", "TC-2"]

    await go(env, run_id, engine, gw, attempt=2, wf="wf-2")
    report = await report_of(env, run_id)
    if writes:
        assert len(engine.requests) == 1, "tests that may change data must never start twice"
        assert report.verdict == "inconclusive" and report.execution_error.code == "EXECUTION_INTERRUPTED"
        assert report.counts == {"inconclusive": 2}
    else:
        assert len(engine.requests) == 2 and report.verdict == "passed"
    assert len(gw.calls) == 1


async def test_worker_killed_during_planning_plans_again(env):  # noqa: F811
    entered = asyncio.Event()

    async def script(i: int, body: Dict[str, Any]) -> Any:
        if i == 0:
            entered.set()
            await asyncio.Event().wait()
        return ok(READ)

    engine, gw = FakeEngine(), FakeGateway(script)
    run_id = await new_run(env)
    await crash_in(env, run_id, engine, gw, entered)
    await go(env, run_id, engine, gw, attempt=2)
    assert (await report_of(env, run_id)).verdict == "passed" and len(engine.requests) == 1


@pytest.mark.parametrize("lost_checkpoints", [False, True])
@pytest.mark.parametrize("finished", [False, True])
async def test_recorded_execution_decides_even_if_the_graph_starts_over(env, no_dispatch, finished, lost_checkpoints):  # noqa: F811
    """Crash right after the record was written; optionally the checkpoints are gone as well."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def empty_store():
        yield MemorySaver()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        return completed(request, passed("TC-1"), failed("TC-2"))

    class Killed(BaseException):
        pass

    engine, gw = FakeEngine(MAY_WRITE, work), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    await decide(env, (await approvals(env, run_id))[0].id, "approved")

    from qa_agentos.runtime.testruns import graph as module

    finish = module.finish_execution

    async def die_after_recording(*args: Any, **kwargs: Any) -> None:
        if finished:
            await finish(*args, **kwargs)
        raise Killed

    with patch.object(module, "finish_execution", die_after_recording), pytest.raises(Killed):
        await go(env, run_id, engine, gw, wf="wf-2")

    if lost_checkpoints:
        env = {**env, "cpf": empty_store}
    await go(env, run_id, engine, gw, attempt=2, wf="wf-2")
    report = await report_of(env, run_id)
    assert len(engine.requests) == 1 and len(gw.calls) == 1 and len(await approvals(env, run_id)) == 1
    assert report.verdict == ("failed" if finished else "inconclusive")
    assert report.approval_id is not None


@pytest.mark.parametrize("writes", [False, True])
async def test_engine_error_is_retried_only_if_nothing_can_have_changed(env, no_dispatch, writes):  # noqa: F811
    async def work(request: ExecutionRequest) -> ExecutionResult:
        if len(engine.requests) == 1:
            raise ConnectionError("runner went away: secret-token")
        return completed(request)

    engine = FakeEngine(MAY_WRITE if writes else READ_ONLY, work)
    gw = FakeGateway(always(WRITE if writes else READ))
    if writes:
        run_id = await waiting_run(env, engine, gw)
        await decide(env, (await approvals(env, run_id))[0].id, "approved")
        await go(env, run_id, engine, gw, wf="wf-2")
        report = await report_of(env, run_id)
        assert report.verdict == "inconclusive" and report.execution_error.code == "ENGINE_ERROR"
        assert "secret-token" not in report.model_dump_json() and len(engine.requests) == 1
    else:
        run_id = await new_run(env)
        with pytest.raises(EngineFailedError, match="ConnectionError") as error:
            await go(env, run_id, engine, gw)
        assert "secret-token" not in str(error.value) and error.value.__context__ is None
        await go(env, run_id, engine, gw, attempt=2)
        assert (await report_of(env, run_id)).verdict == "passed" and len(engine.requests) == 2
        steps = [(s.attempt, s.status) for s in (await load(env, run_id))["steps"] if s.step_type == "test_execution"]
        assert steps == [(1, "failed"), (2, "succeeded")]


async def test_tests_that_never_started_may_start_again_even_if_they_change_data(env, no_dispatch):  # noqa: F811
    killed = asyncio.Event()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        if len(engine.requests) == 1:
            raise EngineNotStartedError("The test runner cannot be reached.")
        killed.set()
        await asyncio.Event().wait()
        raise AssertionError

    engine = FakeEngine(MAY_WRITE, work)
    gw = FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gw)
    await decide(env, (await approvals(env, run_id))[0].id, "approved")
    with pytest.raises(EngineFailedError, match="EngineNotStartedError"):
        await go(env, run_id, engine, gw, wf="wf-2")
    [step] = [s for s in (await load(env, run_id))["steps"] if s.step_type == "test_execution"]
    assert step.error["code"] == "ENGINE_NOT_STARTED"
    async with env["sf"]() as s:  # a new start under the same attempt must not keep the old error
        run = await s.get(Run, run_id)
        again = engine.requests[0].model_copy(update={"execution_id": uuid.uuid4()})
        values = {"target_name": "x", "titles": {case_id: case_id for case_id in again.plan.case_ids}}
        restarted = await start_execution(s, run, again, step.input_data["payload_hash"], step.step_number, **values)
        assert restarted.id == step.id and restarted.error is None
        # It ends as not started too, so the tests may still start.
        await finish_execution(s, run, restarted, again.attempt, error={"code": "ENGINE_NOT_STARTED", "message": "x"})
        await s.commit()
    await crash_in(env, run_id, engine, gw, killed, attempt=2, wf="wf-2")
    await go(env, run_id, engine, gw, attempt=3, wf="wf-2")
    report = await report_of(env, run_id)
    assert len(engine.requests) == 2
    assert report.verdict == "inconclusive" and report.execution_error.code == "EXECUTION_INTERRUPTED"


async def test_result_that_does_not_match_the_request_is_inconclusive(env):  # noqa: F811
    async def work(request: ExecutionRequest) -> ExecutionResult:
        return completed(request, passed("TC-1"))  # TC-2 is missing

    run_id = await new_run(env)
    await go(env, run_id, FakeEngine(work=work), FakeGateway(always(READ)))
    report = await report_of(env, run_id)
    assert report.verdict == "inconclusive" and report.execution_error.code == "RESULT_INVALID"


async def test_engine_that_ignores_its_time_limit_is_stopped(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr("qa_agentos.runtime.testruns.graph.JOB_TIMEOUT_GRACE_SECONDS", 0.0)

    async def work(request: ExecutionRequest) -> ExecutionResult:
        await asyncio.sleep(60)
        raise AssertionError

    engine = FakeEngine(work=work)
    limits = ExecutionLimits(action_timeout_ms=1000, case_timeout_ms=1000, job_timeout_ms=1000)
    engine.target = engine.target.model_copy(update={"limits": limits})
    run_id = await new_run(env)
    await asyncio.wait_for(go(env, run_id, engine, FakeGateway(always(READ))), timeout=15)
    report = await report_of(env, run_id)
    assert report.verdict == "inconclusive" and report.execution_status == "timed_out" and engine.stopped == 1


# --------------------------------------------------------------------------- cancellation and heartbeat


@pytest.mark.parametrize("during", ["tests", "model_call"])
async def test_cancelling_stops_the_work_in_progress(env, quick_checks, during):  # noqa: F811
    """No signal from the queue is needed: the worker notices by itself."""
    entered, model_stopped = asyncio.Event(), asyncio.Event()

    async def hang(*_: Any) -> Any:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            model_stopped.set()

    engine = FakeEngine(work=hang)
    gw = FakeGateway(always(READ) if during == "tests" else hang)
    run_id = await new_run(env) if during == "tests" else await make_run(env)  # model calls: ordinary agents too
    worker = asyncio.create_task(go(env, run_id, engine, gw))
    await asyncio.wait_for(entered.wait(), timeout=20)
    started = time.monotonic()
    async with env["sf"]() as s:
        await RunsService.cancel_run(s, run_id, env["project"].id, owner(env), dispatcher=MagicMock())
    result = await asyncio.wait_for(worker, timeout=10)
    assert result["status"] == "cancelled" and time.monotonic() - started < 3
    assert model_stopped.is_set()
    final = await load(env, run_id)
    assert final["run"].status == "cancelled" and all(s.status != "running" for s in final["steps"])


async def test_newer_attempt_stops_the_old_job(env, quick_checks):  # noqa: F811
    entered = asyncio.Event()

    async def hang(request: ExecutionRequest) -> ExecutionResult:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError

    engine = FakeEngine(work=hang)
    run_id = await new_run(env)
    worker = asyncio.create_task(go(env, run_id, engine, FakeGateway(always(READ))))
    await asyncio.wait_for(entered.wait(), timeout=20)
    async with env["sf"]() as s:
        await s.execute(update(Run).where(Run.id == run_id).values(attempt=2))
        await s.commit()
    assert (await asyncio.wait_for(worker, timeout=10))["status"] == "superseded"
    assert engine.stopped == 1 and (await load(env, run_id))["run"].status == "running"


async def test_guard_keeps_the_heartbeat_fresh_and_survives_database_errors(env, pg_engine):  # noqa: F811
    old = utc_now() - timedelta(hours=1)
    run_id = await make_run(env, status="running", heartbeat_at=old)
    guard = RunGuard(pg_engine, run_id, 1, 0.05)

    async def work() -> str:
        await asyncio.sleep(0.4)
        return "done"

    with patch.object(RunGuard, "_beat", side_effect=OSError("database away")):
        assert await guard(work()) == "done"
    assert (await load(env, run_id))["run"].heartbeat_at == old
    assert await guard(work()) == "done"
    assert (await load(env, run_id))["run"].heartbeat_at > old + timedelta(minutes=59)


async def test_guard_stops_work_of_a_deleted_run(pg_engine):
    with pytest.raises(RunStoppedError, match="deleted"):
        await RunGuard(pg_engine, uuid.uuid4(), 1, 0.05)(asyncio.sleep(30))


# --------------------------------------------------------------------------- choosing the graph


@pytest.mark.parametrize("kind,code", [("sql_test", "UNKNOWN_AGENT_KIND"), ("browser_test", "TEST_ENGINE_UNAVAILABLE")])
async def test_kind_without_graph_or_engine_fails_clearly(env, kind, code):  # noqa: F811
    gw = FakeGateway(always(READ))
    run_id = await make_run(env, resolved_agent={"slug": "x", "kind": kind})
    await go(env, run_id, FakeEngine(), gw)
    run = (await load(env, run_id))["run"]
    assert (run.status, run.error_code) == ("failed", code) and kind in run.error_message and gw.calls == []


def test_engine_must_match_the_agent_kind():
    with pytest.raises(ValueError, match="cannot run agents of kind"):
        RunExecutor(MagicMock(), MagicMock(), test_engines={"browser_test": FakeEngine()})


def test_registry_refuses_an_unknown_kind(tmp_path):
    (tmp_path / "agents").mkdir()
    agent = {"slug": "a", "kind": "sql_test", "system_prompt": "x", "input_schema": {"type": "object"}, "output_schema": {"type": "object"}}
    path = tmp_path / "agents" / "a.yaml"
    path.write_text(json.dumps(agent))
    with pytest.raises(RegistryValidationError, match="unknown kind 'sql_test'"):
        load_agents_catalog(tmp_path, [])
    path.write_text(json.dumps({**agent, "kind": "api_test"}))
    assert load_agents_catalog(tmp_path, [])[0].kind == "api_test"
