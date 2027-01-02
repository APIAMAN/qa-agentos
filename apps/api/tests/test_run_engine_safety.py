"""Run engine safety: pausing and resuming, approvals of ended runs, interrupted tools, worker pools.

Uses the PostgreSQL environment of ``test_m3_reliability`` (row locks, durable checkpoints).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, TypedDict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from qa_agentos.core.config import Settings
from qa_agentos.core.errors import ConflictError
from qa_agentos.models.domain import AgentDefinition, AgentVersion, Approval, Run, RunStep, ToolDefinition
from qa_agentos.modules.approvals.service import ApprovalsService
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.runs.dispatcher import HatchetDispatcher, InlineDispatcher, set_dispatcher
from qa_agentos.modules.runs.pools import pool_for_run
from qa_agentos.modules.runs.recovery import reap_stale_runs
from qa_agentos.modules.runs.schemas import RunCreateRequest
from qa_agentos.modules.runs.service import RunsService
from qa_agentos.modules.runs.sweeper import sweep_outbox
from qa_agentos.runtime.events import RunStateManager, commit_and_publish, utc_now
from qa_agentos.runtime.executor import RunExecutor
from qa_agentos.runtime.tools.dispatcher import ToolDispatcher, ToolExecutionContext, ToolInvocationRequest
from qa_agentos.runtime.tools.errors import ToolInterruptedError
from qa_agentos.workers.main import RUN_TASKS, outbox_sweeper_task, worker_tasks
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_m3_reliability import (  # noqa: F401 (fixtures)
    VALID_OUTPUT,
    FakeGateway,
    _cleanup,
    always,
    env,
    load,
    make_run,
    ok,
    run_worker,
)

GRAPH = "qa_agentos.runtime.executor.build_generic_react_graph"


def owner(env: Dict[str, Any]) -> Identity:  # noqa: F811
    return Identity(project_id=env["project"].id, role="owner", scopes=["*"])


async def request_approval(env: Dict[str, Any], run_id: uuid.UUID) -> uuid.UUID:  # noqa: F811
    async with env["sf"]() as s:
        approval = await ApprovalsService.create_approval(s, owner(env), env["project"].id, run_id, "test", "ok?")
        return approval.id


async def decide(env: Dict[str, Any], approval_id: uuid.UUID, decision: str) -> str:  # noqa: F811
    async with env["sf"]() as s:
        try:
            await ApprovalsService.decide_approval(s, owner(env), env["project"].id, approval_id, decision)
            return decision
        except ConflictError:
            return "conflict"


async def approvals(env: Dict[str, Any], run_id: uuid.UUID) -> List[Approval]:  # noqa: F811
    async with env["sf"]() as s:
        return list((await s.execute(select(Approval).where(Approval.run_id == run_id))).scalars().all())


@pytest.fixture
def no_dispatch():
    dispatcher = MagicMock()
    set_dispatcher(dispatcher)
    yield dispatcher
    set_dispatcher(None)


# --------------------------------------------------------------------------- pause and resume


class PauseState(TypedDict, total=False):
    status: str
    final_output: Dict[str, Any]


class PausingGraph:
    """plan -> gate -> execute. The plan leaves ``status: succeeded`` in the state, as a validated model
    answer does, so finalizing a paused run would report success without running ``execute``."""

    def __init__(self, env: Dict[str, Any], *, ask: bool = True, decide_first: Optional[str] = None) -> None:  # noqa: F811
        self.env, self.ask, self.decide_first = env, ask, decide_first
        self.nodes: List[str] = []

    async def _plan(self, state: PauseState, config: RunnableConfig) -> Dict[str, Any]:
        self.nodes.append("plan")
        return {"status": "succeeded", "final_output": {"summary": "only a plan", "test_cases": []}}

    async def _gate(self, state: PauseState, config: RunnableConfig) -> Dict[str, Any]:
        self.nodes.append("gate")
        run_id = uuid.UUID(config["configurable"]["thread_id"])
        found = await approvals(self.env, run_id)
        if any(a.status == "approved" for a in found):
            return {"status": "running"}
        if self.ask and not found:
            approval_id = await request_approval(self.env, run_id)
            if self.decide_first:  # the decision arrives before the worker has finished pausing
                assert await decide(self.env, approval_id, self.decide_first) == self.decide_first
        interrupt("waiting for approval")
        raise AssertionError("unreachable")

    async def _execute(self, state: PauseState, config: RunnableConfig) -> Dict[str, Any]:
        self.nodes.append("execute")
        return {"status": "succeeded", "final_output": VALID_OUTPUT}

    def build(self, checkpointer: Any = None, interrupt_after: Any = None) -> Any:
        graph = StateGraph(PauseState)
        graph.add_node("plan", self._plan)
        graph.add_node("gate", self._gate)
        graph.add_node("execute", self._execute)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "gate")
        graph.add_edge("gate", "execute")
        graph.add_edge("execute", END)
        return graph.compile(checkpointer=checkpointer)


async def test_paused_run_waits_and_continues_after_approval(env, no_dispatch):  # noqa: F811
    graph, gw = PausingGraph(env), FakeGateway(always(VALID_OUTPUT))
    run_id = await make_run(env)
    with patch(GRAPH, graph.build):
        first = await run_worker(env, run_id, gw, attempt=1, wf="wf-1")
        assert first["status"] == "waiting_for_approval"
        [approval] = await approvals(env, run_id)
        assert await decide(env, approval.id, "approved") == "approved"
        second = await run_worker(env, run_id, gw, attempt=1, wf="wf-2")
    assert second["status"] == "succeeded"
    assert graph.nodes == ["plan", "gate", "gate", "execute"], "the plan must survive the pause"


async def test_approval_before_the_pause_completes_never_finishes_the_run(env, no_dispatch):  # noqa: F811
    graph, gw = PausingGraph(env, decide_first="approved"), FakeGateway(always(VALID_OUTPUT))
    run_id = await make_run(env)
    with patch(GRAPH, graph.build):
        first = await run_worker(env, run_id, gw, attempt=1, wf="wf-1")
        paused = (await load(env, run_id))["run"]
        assert first["status"] == "running" and paused.status == "running"
        assert paused.output_payload is None and paused.resume_requested_at is not None
        assert "execute" not in graph.nodes
        second = await run_worker(env, run_id, gw, attempt=1, wf="wf-2")
    assert second["status"] == "succeeded"
    assert (await load(env, run_id))["run"].output_payload == VALID_OUTPUT
    assert graph.nodes == ["plan", "gate", "gate", "execute"]


async def test_rejection_before_the_pause_completes_cancels_the_run(env, no_dispatch):  # noqa: F811
    graph = PausingGraph(env, decide_first="rejected")
    run_id = await make_run(env)
    with patch(GRAPH, graph.build):
        result = await run_worker(env, run_id, FakeGateway(always(VALID_OUTPUT)), attempt=1, wf="wf-1")
    assert result["status"] == "cancelled"
    assert "execute" not in graph.nodes


async def test_resume_claimed_while_the_old_worker_is_still_pausing(env, no_dispatch):  # noqa: F811
    """The resume delivery may overtake the pausing worker; the old one must then change nothing."""
    graph, gw = PausingGraph(env, decide_first="approved"), FakeGateway(always(VALID_OUTPUT))
    run_id = await make_run(env)
    resumed: List[Dict[str, Any]] = []
    original = PausingGraph._gate

    async def gate(state: PauseState, config: RunnableConfig) -> Dict[str, Any]:
        try:
            return await original(graph, state, config)
        finally:
            if not resumed:
                resumed.append({})
                resumed[0] = await run_worker(env, run_id, gw, attempt=1, wf="wf-2")

    graph._gate = gate  # type: ignore[method-assign]
    with patch(GRAPH, graph.build):
        first = await run_worker(env, run_id, gw, attempt=1, wf="wf-1")
    assert resumed[0]["status"] == "succeeded"
    assert first["status"] in ("superseded", "succeeded")
    final = await load(env, run_id)
    assert final["run"].status == "succeeded" and final["run"].attempt == 2
    assert final["run"].output_payload == VALID_OUTPUT
    assert [e.to_status for e in final["events"]].count("succeeded") == 1
    assert graph.nodes.count("execute") == 1


async def test_pause_without_an_approval_fails_clearly(env):  # noqa: F811
    run_id = await make_run(env)
    with patch(GRAPH, PausingGraph(env, ask=False).build):
        result = await run_worker(env, run_id, FakeGateway(always(VALID_OUTPUT)), attempt=1, wf="wf-1")
    assert result["status"] == "failed"
    assert (await load(env, run_id))["run"].error_code == "PAUSED_WITHOUT_APPROVAL"


async def test_checkpoint_is_saved_before_the_executor_returns_from_a_pause(env):  # noqa: F811
    """An approval created through the API pauses the run between steps; slow storage must not lose the step."""

    class SlowSaver(MemorySaver):
        async def aput(self, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(0.2)
            return await super().aput(*args, **kwargs)

    run_id = await make_run(env)

    async def script(i: int, body: Dict[str, Any]) -> Any:
        await request_approval(env, run_id)
        return ok(VALID_OUTPUT)

    saver = SlowSaver()
    async with env["sf"]() as s:
        run = await s.get(Run, run_id)
        result = await RunExecutor(s, FakeGateway(script).client(), checkpointer=saver).execute_run(run)
    assert result.status == "waiting_for_approval"
    saved = await saver.aget({"configurable": {"thread_id": str(run_id)}})
    assert saved is not None and saved["channel_values"]["model_calls_count"] == 1


async def test_inline_dispatcher_resumes_after_a_quick_approval(env):  # noqa: F811
    graph = PausingGraph(env, decide_first="approved")
    run_id = await make_run(env)
    dispatcher = InlineDispatcher(env["sf"], FakeGateway(always(VALID_OUTPUT)).client())
    set_dispatcher(dispatcher)
    try:
        with patch(GRAPH, graph.build):
            dispatcher.dispatch(run_id)
            await dispatcher.wait_for_run(run_id, timeout=20)
    finally:
        set_dispatcher(None)
    assert (await load(env, run_id))["run"].status == "succeeded"
    assert graph.nodes == ["plan", "gate", "gate", "execute"]


# --------------------------------------------------------------------------- approvals of ended runs


async def test_cancelling_a_run_closes_its_pending_approvals(env):  # noqa: F811
    run_id = await make_run(env)
    first, second = await request_approval(env, run_id), await request_approval(env, run_id)
    async with env["sf"]() as s:
        await RunsService.cancel_run(s, run_id, env["project"].id, owner(env))
    assert {(a.id, a.status) for a in await approvals(env, run_id)} == {(first, "cancelled"), (second, "cancelled")}
    assert all(a.decided_at and a.decision_by is None for a in await approvals(env, run_id))
    assert await decide(env, first, "approved") == "conflict"


async def test_rejecting_keeps_the_decision_and_closes_the_others(env):  # noqa: F811
    run_id = await make_run(env)
    first, second = await request_approval(env, run_id), await request_approval(env, run_id)
    assert await decide(env, first, "rejected") == "rejected"
    assert {a.id: a.status for a in await approvals(env, run_id)} == {first: "rejected", second: "cancelled"}


async def test_no_approval_can_be_requested_for_an_ended_run(env):  # noqa: F811
    run_id = await make_run(env, status="cancelled")
    with pytest.raises(ConflictError):
        await request_approval(env, run_id)


async def test_approval_requested_while_the_run_is_being_cancelled(env):  # noqa: F811
    """The request waits for the cancellation, so it cannot leave a pending approval on an ended run."""
    run_id = await make_run(env, status="waiting_for_approval")
    async with env["sf"]() as s:
        run = await s.get(Run, run_id)
        await RunStateManager(s, run).transition_to("cancelled")
        request = asyncio.create_task(request_approval(env, run_id))
        await asyncio.sleep(0.5)
        await commit_and_publish(s)
    with pytest.raises(ConflictError):
        await asyncio.wait_for(request, timeout=10)
    assert await approvals(env, run_id) == []


@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_concurrent_decision_and_cancellation_agree(env, no_dispatch, decision):  # noqa: F811
    """Either order is fine, but the run must end cancelled, with no pending approval and no deadlock."""

    async def cancel(run_id: uuid.UUID) -> str:
        async with env["sf"]() as s:
            return (await RunsService.cancel_run(s, run_id, env["project"].id, owner(env))).status

    for _ in range(15):
        run_id = await make_run(env)
        approval_id = await request_approval(env, run_id)
        outcome, status = await asyncio.wait_for(
            asyncio.gather(decide(env, approval_id, decision), cancel(run_id)), timeout=10
        )
        [approval] = await approvals(env, run_id)
        final = await load(env, run_id)
        assert status == "cancelled" and final["run"].status == "cancelled"
        assert approval.status == (decision if outcome == decision else "cancelled")
        assert [e.to_status for e in final["events"]].count("cancelled") == 1


async def test_decision_waits_for_the_run_lock_before_locking_the_approval(env, no_dispatch):  # noqa: F811
    """Deterministic lock order: while another transaction holds the run, a decision holds nothing."""
    run_id = await make_run(env)
    approval_id = await request_approval(env, run_id)
    async with env["sf"]() as holder:
        await holder.execute(select(Run.id).where(Run.id == run_id).with_for_update())
        waiting = asyncio.create_task(decide(env, approval_id, "approved"))
        await asyncio.sleep(0.5)
        assert not waiting.done()
        await holder.execute(select(Approval.id).where(Approval.id == approval_id).with_for_update(nowait=True))
        await holder.rollback()
    assert await asyncio.wait_for(waiting, timeout=10) == "approved"


async def test_payload_hash_is_unique_per_run_and_optional(env):  # noqa: F811
    one, two = await make_run(env), await make_run(env)

    async def add(run_id: uuid.UUID, payload_hash: Optional[str]) -> None:
        async with env["sf"]() as s:
            s.add(Approval(run_id=run_id, action_type="t", prompt_text="t", payload_hash=payload_hash))
            await s.commit()

    for run_id, value in [(one, None), (one, None), (one, "a" * 64), (one, "b" * 64), (two, "a" * 64)]:
        await add(run_id, value)
    with pytest.raises(IntegrityError):
        await add(one, "a" * 64)


# --------------------------------------------------------------------------- interrupted tools


async def set_tool(env: Dict[str, Any], *, idempotent: bool) -> None:  # noqa: F811
    async with env["sf"]() as s:
        tool = (await s.execute(select(ToolDefinition).where(ToolDefinition.name == env["tool_name"]))).scalar_one()
        tool.implementation, tool.idempotent = "custom:effect", idempotent
        await s.commit()


def tool_then_report(env: Dict[str, Any]) -> FakeGateway:  # noqa: F811
    call = {"tool_calls": [{"tool": env["tool_name"], "version": "1.0.0", "input_data": {"message": "pay"}}]}

    async def script(i: int, body: Dict[str, Any]) -> Any:
        return ok(VALID_OUTPUT if "result:" in str(body["messages"]) else call)

    return FakeGateway(script)


@pytest.mark.parametrize("idempotent", [False, True])
async def test_worker_killed_inside_a_tool(env, idempotent):  # noqa: F811
    """The worker dies after the side effect and before its result is recorded."""
    await set_tool(env, idempotent=idempotent)
    effects: List[int] = []
    entered = asyncio.Event()

    async def effect(input_data: Any, context: Any) -> Dict[str, Any]:
        effects.append(context.attempt)
        if context.attempt == 1:
            entered.set()
            await asyncio.Event().wait()
        return {"echoed_message": input_data["message"]}

    gw = tool_then_report(env)
    run_id = await make_run(env)
    impls = {"custom:effect": effect}
    worker = asyncio.create_task(run_worker(env, run_id, gw, attempt=1, wf="wf-1", tool_implementations=impls))
    await asyncio.wait_for(entered.wait(), timeout=20)
    started = [s for s in (await load(env, run_id))["steps"] if s.step_type == "tool_call"]
    assert [(s.status, s.finished_at) for s in started] == [("running", None)], "recorded before the tool runs"
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)

    result = await run_worker(env, run_id, gw, attempt=2, wf="wf-1", tool_implementations=impls)
    final = await load(env, run_id)
    tool_steps = [(s.attempt, s.status) for s in final["steps"] if s.step_type == "tool_call"]
    if idempotent:
        assert result["status"] == "succeeded" and effects == [1, 2]
        assert tool_steps == [(1, "failed"), (2, "succeeded")]
    else:
        assert result["status"] == "failed" and effects == [1], "the side effect must not be repeated"
        assert final["run"].error_code == "TOOL_INTERRUPTED"
        assert tool_steps == [(1, "failed"), (2, "failed")]
    assert all(s.finished_at for s in final["steps"]), "no step of an ended run may look active"


async def test_interrupted_tool_is_refused_at_another_step_too(env):  # noqa: F811
    """Without a usable checkpoint the graph starts over and may ask for the tool at a different step."""
    await set_tool(env, idempotent=False)
    effect = AsyncMock(return_value={"echoed_message": "x"})
    run_id = await make_run(env, status="running", attempt=2)
    async with env["sf"]() as s:
        s.add(
            RunStep(
                run_id=run_id, step_number=2, step_type="tool_call", node=f"tool:{env['tool_name']}@1.0.0", attempt=1,
                input_data={"message": "pay"}, status="running",
            )
        )
        await s.commit()
        version = await s.get(AgentVersion, env["version"].id)
        dispatcher = ToolDispatcher(s, custom_implementations={"custom:effect": effect}, commit_on_record=True)
        with pytest.raises(ToolInterruptedError):
            await dispatcher.dispatch(
                ToolInvocationRequest(env["tool_name"], "1.0.0", {"message": "pay again"}),
                ToolExecutionContext(run_id, 4, env["project"].id, version, attempt=2),
            )
    effect.assert_not_awaited()


async def test_tool_finishing_after_the_run_was_cancelled_records_what_happened(env):  # noqa: F811
    await set_tool(env, idempotent=False)
    run_id = await make_run(env, status="running")

    async def effect(input_data: Any, context: Any) -> Dict[str, Any]:
        async with env["sf"]() as other:
            await RunsService.cancel_run(other, run_id, env["project"].id, owner(env))
        [closed] = (await load(env, run_id))["steps"]
        assert (closed.status, closed.error["code"]) == ("failed", "STEP_INTERRUPTED")
        return {"echoed_message": "x"}

    async with env["sf"]() as s:
        version = await s.get(AgentVersion, env["version"].id)
        await ToolDispatcher(s, custom_implementations={"custom:effect": effect}, commit_on_record=True).dispatch(
            ToolInvocationRequest(env["tool_name"], "1.0.0", {"message": "x"}),
            ToolExecutionContext(run_id, 1, env["project"].id, version),
        )
    [step] = (await load(env, run_id))["steps"]
    assert (step.status, step.error) == ("succeeded", None)


async def test_tool_events_are_published_when_it_starts_and_ends(env):  # noqa: F811
    await set_tool(env, idempotent=True)
    published: List[str] = []
    seen_by_tool: List[str] = []

    async def record(payload: Any) -> bool:
        published.append(payload.event)
        return True

    async def effect(input_data: Any, context: Any) -> Dict[str, Any]:
        seen_by_tool.extend(published)
        return {"echoed_message": "x"}

    run_id = await make_run(env, status="running")
    with patch("qa_agentos.runtime.pubsub.publish_run_event", side_effect=record):
        async with env["sf"]() as s:
            version = await s.get(AgentVersion, env["version"].id)
            await ToolDispatcher(s, custom_implementations={"custom:effect": effect}, commit_on_record=True).dispatch(
                ToolInvocationRequest(env["tool_name"], "1.0.0", {"message": "x"}),
                ToolExecutionContext(run_id, 1, env["project"].id, version),
            )
    assert seen_by_tool == ["step.started"]
    assert published == ["step.started", "step.completed"]


# --------------------------------------------------------------------------- worker pools

KINDS = [
    (None, "agent"),  # created before the snapshot existed
    ({"slug": "x"}, "agent"),
    ({"kind": None}, "agent"),
    ({"kind": "generic_react"}, "agent"),
    ({"kind": "api_test"}, "api"),
    ({"kind": "browser_test"}, "browser"),
]


@pytest.mark.parametrize("resolved_agent,pool", KINDS)
def test_pool_for_run(resolved_agent, pool):
    assert pool_for_run(resolved_agent) == pool


class TaskSpy:
    """Replaces every pool's Hatchet task and records which one received which run."""

    def __init__(self) -> None:
        self.sent: List[Any] = []
        self.tasks = {pool: self._task(pool) for pool in RUN_TASKS}

    def _task(self, pool: str) -> Any:
        async def send(data: Any) -> Any:
            self.sent.append((pool, uuid.UUID(data.run_id)))
            ref = MagicMock()
            ref.workflow_run_ref.workflow_run_id = f"wf-{pool}"
            return ref

        return MagicMock(aio_run_no_wait=send)


@pytest.fixture
def spy():
    spy = TaskSpy()
    with patch("qa_agentos.workers.main.RUN_TASKS", spy.tasks):
        yield spy


@pytest.mark.parametrize("kind,pool", [("generic_react", "agent"), ("api_test", "api"), ("browser_test", "browser")])
async def test_new_resumed_and_recovered_runs_reach_their_pool(env, spy, kind, pool):  # noqa: F811
    dispatcher = HatchetDispatcher(MagicMock(), env["sf"])
    agent = {"slug": "x", "kind": kind}
    old = utc_now() - timedelta(hours=2)

    new = await make_run(env, resolved_agent=agent)
    assert await dispatcher.enqueue(new) == f"wf-{pool}"
    assert (await load(env, new))["run"].hatchet_run_id == f"wf-{pool}"

    resumed = await make_run(env, resolved_agent=agent)
    approval_id = await request_approval(env, resumed)
    set_dispatcher(dispatcher)
    try:
        assert await decide(env, approval_id, "approved") == "approved"
        await dispatcher.shutdown()
    finally:
        set_dispatcher(None)

    unsent = await make_run(env, resolved_agent=agent, created_at=old)
    assert await sweep_outbox(env["sf"], dispatcher, threshold_seconds=60) == 1

    lost_resume = await make_run(
        env, status="running", resolved_agent=agent, heartbeat_at=old, resume_requested_at=old
    )
    assert (await reap_stale_runs(env["sf"], dispatcher, stale_after_seconds=600)).resume_redispatched == [lost_resume]

    assert spy.sent == [(pool, new), (pool, resumed), (pool, unsent), (pool, lost_resume)]


async def test_kind_is_fixed_when_the_run_is_created(env):  # noqa: F811
    """A registry change must not move existing runs; replays keep the kind of the original."""
    async with env["sf"]() as s:
        agent = await s.get(AgentDefinition, env["version"].agent_id)
        agent.agent_type = "api_test"
        await s.commit()
        slug = agent.slug
    resolver = MagicMock()
    resolver.resolve_all = AsyncMock(return_value={})
    with patch("qa_agentos.modules.runs.service.ModelResolver.from_settings", return_value=resolver):
        async with env["sf"]() as s:
            run, _ = await RunsService.create_run(
                s, owner(env), RunCreateRequest(agent=slug, input={"feature": "x"}), x_project_id=env["project"].id
            )
    async with env["sf"]() as s:
        agent = await s.get(AgentDefinition, env["version"].agent_id)
        agent.agent_type = "generic_react"
        await s.commit()
        replay = await RunsService.replay_run(s, run.id, env["project"].id, owner(env))
    assert run.resolved_agent["kind"] == replay.resolved_agent["kind"] == "api_test"


async def test_executor_keeps_the_kind_when_it_resolves_the_model_itself(env):  # noqa: F811
    run_id = await make_run(env, resolved_agent={"slug": "x", "kind": "generic_react"})
    async with env["sf"]() as s:
        (await s.get(AgentDefinition, env["version"].agent_id)).agent_type = "api_test"  # changed after creation
        run = await s.get(Run, run_id)
        from qa_agentos.runtime.gateway.resolution import ResolvedModel

        model = ResolvedModel.from_snapshot(run.resolved_models["planner"], "planner")
        run.resolved_models = {}
        await s.commit()
    resolver = MagicMock()
    resolver.resolve = AsyncMock(return_value=model)
    await run_worker(env, run_id, FakeGateway(always(VALID_OUTPUT)), attempt=1, wf="wf-1", model_resolver=resolver)
    assert (await load(env, run_id))["run"].resolved_agent["kind"] == "generic_react"


def test_worker_registers_only_the_tasks_of_its_pools():
    assert worker_tasks({"agent"}) == [RUN_TASKS["agent"], outbox_sweeper_task]
    assert worker_tasks({"api", "browser"}) == [RUN_TASKS["api"], RUN_TASKS["browser"]]
    assert worker_tasks(Settings(_env_file=None).worker_pools) == [*RUN_TASKS.values(), outbox_sweeper_task]
    assert Settings(_env_file=None, WORKER_POOLS=" API, browser ,").worker_pools == {"api", "browser"}
    for invalid in (set(), {"agent", "gpu"}):
        with pytest.raises(ValueError, match="WORKER_POOLS"):
            worker_tasks(invalid)


def test_every_pool_has_its_own_hatchet_task_and_agent_run_keeps_its_name():
    names = [task.name for task in RUN_TASKS.values()]
    assert names == ["agent_run", "api_test_run", "browser_test_run"]
