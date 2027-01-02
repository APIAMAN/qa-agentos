"""Graph of the test agents (``api_test``, ``browser_test``).

    prepare -> plan (model) -> check_plan -> approval_gate -> execute -> verdict -> finish

Only ``plan`` calls a model. Everything that decides what may run, and what the results mean, is code.
See docs/adr/ADR-006-test-run-graph.md.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence

import jsonschema
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from qa_agentos.core.agent_kinds import SAVED_PLAN_INPUT
from qa_agentos.execution_contracts import (
    ApprovalReference,
    ContractError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    TestPlan,
    execution_payload_hash,
)
from qa_agentos.models.domain import Run, RunStep
from qa_agentos.runtime.events import RunSupersededError, utc_now
from qa_agentos.runtime.graph.nodes import finalize_node, format_user_prompt, generate_node, prepare_node
from qa_agentos.runtime.graph.state import AgentState
from qa_agentos.runtime.guard import RunGuard, RunStoppedError
from qa_agentos.runtime.testruns.approval import approval_text, one_line, require_approval
from qa_agentos.runtime.testruns.engine import (
    CredentialsUnavailableError,
    EngineFailedError,
    EngineInputError,
    EngineNotStartedError,
    PlanRejectedError,
    TargetStore,
    TargetUnavailableError,
    TestEngine,
    TestTarget,
)
from qa_agentos.runtime.testruns.files import STORE_SECONDS, ExecutionFiles, discard_files, store_files
from qa_agentos.runtime.testruns.records import (
    find_execution,
    finish_execution,
    lock_active_run,
    recorded_request,
    recorded_result,
    start_execution,
)
from qa_agentos.runtime.testruns.redaction import redact_result
from qa_agentos.runtime.testruns.verdict import build_report, unknown_result

logger = get_logger(__name__)

#: The engine must stop at ``limits.job_timeout_ms`` itself; this is how long it may take to report that.
JOB_TIMEOUT_GRACE_SECONDS = 60.0
_MAX_PROBLEMS = 50
#: Error code of an execution that was recorded, but that the engine never started.
NOT_STARTED = "ENGINE_NOT_STARTED"


class TestRunState(AgentState, total=False):
    plan_document: Optional[Dict[str, Any]]
    target: Dict[str, Any]
    checked_plan: Dict[str, Any]
    approval_id: Optional[str]
    request: Dict[str, Any]
    result: Dict[str, Any]


@dataclass(frozen=True)
class TestRunContext:
    """What the nodes need besides the state (passed as ``configurable["test_run"]``)."""

    __test__ = False  # not a pytest class

    session: AsyncSession
    run: Run
    engine: TestEngine
    targets: TargetStore
    attempt: int
    guard: RunGuard
    #: Without checkpoints a paused run would start over and ask again for a new plan.
    can_pause: bool


def _context(config: RunnableConfig) -> TestRunContext:
    context: TestRunContext = config["configurable"]["test_run"]
    return context


def _failed(code: str, message: str, **details: Any) -> Dict[str, Any]:
    return {"status": "failed", "error_code": code, "error_message": message, "error_details": details}


async def _check(engine: TestEngine, document: Optional[Dict[str, Any]], target: TestTarget) -> TestPlan:
    """The exact plan to run, or :class:`PlanRejectedError` with everything that is wrong."""
    if not isinstance(document, dict):
        raise PlanRejectedError(["The plan is not a JSON object."])
    errors = sorted(jsonschema.Draft202012Validator(engine.plan_schema).iter_errors(document), key=lambda e: list(map(str, e.path)))
    if errors:
        raise PlanRejectedError([f"/{'/'.join(str(p) for p in e.path)}: {e.message[:500]}" for e in errors[:_MAX_PROBLEMS]])
    try:
        # In a thread: a large plan takes seconds, and the run must keep showing that it is alive.
        return await asyncio.to_thread(engine.check_plan, document, target)
    except ValidationError as exc:
        raise PlanRejectedError(
            [f"/{'/'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors(include_input=False)][:_MAX_PROBLEMS]
        ) from None


async def prepare(state: TestRunState, config: RunnableConfig) -> Dict[str, Any]:
    ctx = _context(config)
    updates = await prepare_node(state, config)

    earlier = await find_execution(ctx.session, ctx.run.id)
    if earlier is not None:
        # The graph starts over without its checkpoint, but tests have already been started. Continue
        # with that execution: a new plan would hide what it may have changed.
        request = recorded_request(earlier)
        logger.warning("Continuing the recorded execution", run_id=str(ctx.run.id), attempt=earlier.attempt)
        return {
            **updates,
            "target": TestTarget(
                target_id=request.target_id, name=str(request.target_id), policy=request.target_policy, limits=request.limits
            ).model_dump(mode="json"),
            "checked_plan": request.plan.model_dump(mode="json"),
            "approval_id": str(request.approval.approval_id) if request.approval else None,
        }

    input_payload = state.get("input_payload") or {}
    try:
        target = await ctx.targets.load_target(ctx.session, ctx.run.project_id, input_payload)
    except TargetUnavailableError as exc:
        return {**updates, **_failed("TARGET_UNAVAILABLE", str(exc))}
    updates["target"] = target.model_dump(mode="json")
    if input_payload.get(SAVED_PLAN_INPUT) is not None:
        updates["plan_document"] = input_payload[SAVED_PLAN_INPUT]
        return updates
    try:
        planning_input = await asyncio.to_thread(ctx.engine.planning_input, input_payload, target)
    except EngineInputError as exc:
        return {**updates, **_failed(exc.code, str(exc))}
    system = [message for message in updates.get("messages", []) if message["role"] == "system"]
    updates["messages"] = [*system, {"role": "user", "content": format_user_prompt(dict(planning_input))}]
    return updates


def route_after_prepare(state: TestRunState) -> str:
    if state.get("status") == "failed":
        return "finish"
    if state.get("checked_plan"):
        return "execute"
    return "check_plan" if "plan_document" in state else "plan"


async def plan(state: TestRunState, config: RunnableConfig) -> Dict[str, Any]:
    planning: Any = {**state, "output_schema": _context(config).engine.plan_schema, "allowed_tools": []}
    updates = await generate_node(planning, config)
    return {**updates, "pending_tool_calls": [], "plan_document": updates["parsed_output"]}


async def check_plan(state: TestRunState, config: RunnableConfig) -> Dict[str, Any]:
    ctx = _context(config)
    try:
        checked = await _check(ctx.engine, state.get("plan_document"), TestTarget.model_validate_json(_json(state["target"])))
    except PlanRejectedError as exc:
        problems = exc.problems
    else:
        return {
            "checked_plan": checked.model_dump(mode="json"),
            "error_code": None,
            "error_message": None,
            "error_details": None,
        }

    repairs = state.get("repair_count", 0)
    is_saved = (state.get("input_payload") or {}).get(SAVED_PLAN_INPUT) is not None
    if is_saved or repairs >= state.get("max_repairs", 2):
        message = "The saved plan is not valid." if is_saved else f"The plan is still not valid after {repairs} repair(s)."
        return _failed("PLAN_INVALID", message, problems=problems)
    bullets = "\n".join(f"- {problem}" for problem in problems)
    return {
        "repair_count": repairs + 1,
        "messages": [
            *state.get("messages", []),
            {
                "role": "user",
                "content": f"Your plan cannot be used ({len(problems)} problem(s)):\n{bullets}\n\n"
                "Fix every problem and answer with the complete corrected plan as JSON.",
            },
        ],
    }


def route_after_check(state: TestRunState) -> str:
    if state.get("status") == "failed":
        return "finish"
    return "approval_gate" if state.get("checked_plan") else "plan"


async def approval_gate(state: TestRunState, config: RunnableConfig) -> Dict[str, Any]:
    """Runs again from the top after every pause, so it must be safe to repeat."""
    ctx = _context(config)
    # The target may have changed while the run waited: check the plan against what applies now. If
    # anything relevant changed, so does the hash, and the old approval no longer counts.
    try:
        target = await ctx.targets.load_target(ctx.session, ctx.run.project_id, state.get("input_payload") or {})
        checked = await _check(ctx.engine, state.get("plan_document"), target)
    except TargetUnavailableError as exc:
        return _failed("TARGET_UNAVAILABLE", str(exc))
    except PlanRejectedError as exc:
        return _failed("PLAN_NO_LONGER_ALLOWED", "The target changed and no longer allows this plan.", problems=exc.problems)

    approval_id: Optional[uuid.UUID] = None
    if target.policy.allow_state_changes:
        if not ctx.can_pause:
            return _failed("CHECKPOINTS_REQUIRED", "This run needs an approval, but checkpoints are disabled.")
        payload_hash = execution_payload_hash(ctx.engine.engine, target.target_id, checked, target.policy)
        text = approval_text(ctx.engine, checked, target, payload_hash)
        approval_id = await require_approval(ctx.session, ctx.run, ctx.attempt, payload_hash, text)
        if approval_id is None:
            interrupt({"waiting_for": "approval", "payload_hash": payload_hash})
    return {
        "target": target.model_dump(mode="json"),
        "checked_plan": checked.model_dump(mode="json"),
        "approval_id": str(approval_id) if approval_id else None,
    }


def route_after_gate(state: TestRunState) -> str:
    return "finish" if state.get("status") == "failed" else "execute"


async def execute(state: TestRunState, config: RunnableConfig) -> Dict[str, Any]:
    ctx = _context(config)
    target = TestTarget.model_validate_json(_json(state["target"]))
    checked = TestPlan.model_validate_json(_json(state["checked_plan"]))
    payload_hash = execution_payload_hash(ctx.engine.engine, target.target_id, checked, target.policy)
    may_change_data = target.policy.allow_state_changes

    await lock_active_run(ctx.session, ctx.run, ctx.attempt)
    if ctx.run.status == "waiting_for_approval":
        # Someone asked for another approval through the API since the gate.
        await ctx.session.commit()
        interrupt({"waiting_for": "approval"})

    step_number = state.get("step_count", 0) + 1
    earlier = await find_execution(ctx.session, ctx.run.id)
    if earlier is not None:
        if earlier.input_data.get("payload_hash") != payload_hash:
            await ctx.session.commit()
            return _failed("EXECUTION_CONFLICT", "This run has already started a different plan.")
        request, result = recorded_request(earlier), recorded_result(earlier)
        if result is None and may_change_data and (earlier.error or {}).get("code") != NOT_STARTED:
            result = unknown_result(
                request,
                ExecutionStatus.FAILED,
                "EXECUTION_INTERRUPTED",
                "The tests were interrupted. They may have changed data, so they were not started again.",
                earlier.created_at,
                utc_now(),
            )
            await finish_execution(ctx.session, ctx.run, earlier, ctx.attempt, result=result)
        if result is not None:
            await ctx.session.commit()
            return _outcome(request, result, earlier.step_number)
        step_number = earlier.step_number

    # Decrypt before the record is written: if this fails, nothing has started. From here on the values
    # exist only in ``request``; the state, records and events get it without its credentials.
    timeout = target.limits.job_timeout_ms / 1000 + JOB_TIMEOUT_GRACE_SECONDS
    try:
        current = await ctx.targets.load_target(ctx.session, ctx.run.project_id, state.get("input_payload") or {})
        if (current.target_id, current.policy) != (target.target_id, target.policy):
            return await _refuse(ctx, earlier, "TARGET_CHANGED", "The target changed after the plan was checked. Start a new run.")
        credentials = await ctx.targets.load_credentials(
            ctx.session, target.target_id, utc_now() + timedelta(seconds=timeout)
        )
    except TargetUnavailableError as exc:
        return await _refuse(ctx, earlier, "TARGET_UNAVAILABLE", str(exc))
    except CredentialsUnavailableError as exc:
        return await _refuse(ctx, earlier, "CREDENTIALS_UNAVAILABLE", str(exc))

    request = ExecutionRequest(
        execution_id=uuid.uuid4(),
        run_id=ctx.run.id,
        attempt=ctx.attempt,
        engine=ctx.engine.engine,
        target_id=target.target_id,
        plan=checked,
        target_policy=target.policy,
        limits=target.limits,
        credentials=credentials,
        approval=(
            ApprovalReference(approval_id=uuid.UUID(state["approval_id"]), payload_hash=payload_hash)
            if state.get("approval_id")
            else None
        ),
    )
    step = await start_execution(
        ctx.session,
        ctx.run,
        request,
        payload_hash,
        step_number,
        target_name=current.name,
        titles={case_id: one_line(ctx.engine.describe_case(checked, case_id)) for case_id in checked.case_ids},
    )
    result = None
    received: Mapping[str, bytes] = {}
    crashed: Optional[str] = None
    not_started = False
    try:
        output = await ctx.guard(ctx.engine.execute(request), timeout=timeout)
        result = redact_result(output.result, request)
        result.check_against(request)
        received = output.files
    except (RunStoppedError, RunSupersededError):
        raise
    except TimeoutError:
        result = _unknown(request, step.created_at, ExecutionStatus.TIMED_OUT, "EXECUTION_TIMED_OUT", "The tests did not finish in time.")
    except ContractError as exc:
        logger.error("Runner result refused", run_id=str(ctx.run.id), code=exc.code, error=exc.message)
        result = _unknown(request, step.created_at, ExecutionStatus.FAILED, "RESULT_INVALID", "The runner's result was not valid.")
    except EngineNotStartedError as exc:
        crashed, not_started = type(exc).__name__, True
        logger.error("Test engine did not start", run_id=str(ctx.run.id), error=str(exc))
    except Exception as exc:
        crashed = type(exc).__name__
        logger.error("Test engine failed", run_id=str(ctx.run.id), error_type=crashed)
        result = _unknown(
            request,
            step.created_at,
            ExecutionStatus.FAILED,
            "ENGINE_ERROR",
            "The test engine failed. The tests may have changed data, so they were not started again.",
        )
    if crashed and (not_started or not may_change_data):
        # Safe to repeat: let the worker retry it. Raised out here so that the original error, whose text
        # may contain a credential, is not attached: workers and checkpoints store error texts.
        error = {"code": NOT_STARTED if not_started else "ENGINE_ERROR", "message": crashed}
        await finish_execution(ctx.session, ctx.run, step, ctx.attempt, error=error)
        raise EngineFailedError(f"The test engine failed ({crashed})")
    assert result is not None
    files = ExecutionFiles()
    if result.artifacts:
        try:
            await _store_files(ctx, request, result, received, files)
        except BaseException:
            await discard_files(files)
            raise
        result = result.model_copy(update={"artifacts": tuple(file.reference for file in files.stored)})
    try:
        await finish_execution(ctx.session, ctx.run, step, ctx.attempt, result=result, files=files)
    except (RunStoppedError, RunSupersededError):
        # Certainly not committed. After any other error the rows may exist, so the files stay.
        await discard_files(files)
        raise
    return _outcome(request, result, step_number)


async def _store_files(
    ctx: TestRunContext,
    request: ExecutionRequest,
    result: ExecutionResult,
    received: Mapping[str, bytes],
    files: ExecutionFiles,
) -> None:
    """The results are known by now, so nothing but the end of the run may stop them from being saved."""
    try:
        await ctx.guard(store_files(request, result, received, ctx.run.project_id, files), timeout=STORE_SECONDS)
    except (RunStoppedError, RunSupersededError):
        raise
    except Exception as exc:
        logger.error("Files of a test execution were not stored", run_id=str(ctx.run.id), error_type=type(exc).__name__)
        known = {file.reference.name for file in files.stored} | {problem["name"] for problem in files.problems}
        files.problems += [{"name": a.name, "reason": "could not be stored"} for a in result.artifacts if a.name not in known]


async def _refuse(ctx: TestRunContext, earlier: Optional[RunStep], code: str, message: str) -> Dict[str, Any]:
    """End the run before the tests start. Also closes the record of an attempt that was interrupted."""
    if earlier is not None:
        await finish_execution(ctx.session, ctx.run, earlier, ctx.attempt, error={"code": code, "message": message})
    await ctx.session.commit()
    return _failed(code, message)


def _unknown(request: ExecutionRequest, started: Any, status: ExecutionStatus, code: str, message: str) -> ExecutionResult:
    return unknown_result(request, status, code, message, started, utc_now())


def _outcome(request: ExecutionRequest, result: ExecutionResult, step_number: int) -> Dict[str, Any]:
    return {
        "request": request.model_dump(mode="json", exclude={"credentials"}),
        "result": result.model_dump(mode="json"),
        "step_count": step_number,
    }


def route_after_execute(state: TestRunState) -> str:
    return "finish" if state.get("status") == "failed" else "verdict"


async def verdict(state: TestRunState, config: RunnableConfig) -> Dict[str, Any]:
    """The run succeeds whatever the tests found; the verdict is in its output."""
    report = build_report(
        ExecutionRequest.from_json(_json(state["request"])), ExecutionResult.from_json(_json(state["result"]))
    )
    return {"status": "succeeded", "final_output": report.model_dump(mode="json")}


def _json(value: Any) -> str:
    return json.dumps(value)


def build_test_run_graph(
    checkpointer: Optional[BaseCheckpointSaver[Any]] = None,
    interrupt_after: Optional[Sequence[str]] = None,
) -> CompiledStateGraph[Any, Any]:
    graph = StateGraph(TestRunState)
    graph.add_node("prepare", prepare)
    graph.add_node("plan", plan)
    graph.add_node("check_plan", check_plan)
    graph.add_node("approval_gate", approval_gate)
    graph.add_node("execute", execute)
    graph.add_node("verdict", verdict)
    graph.add_node("finish", finalize_node)

    def routes(*names: str) -> List[str]:
        return [*names, "finish"]

    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", route_after_prepare, routes("plan", "check_plan", "execute"))
    graph.add_edge("plan", "check_plan")
    graph.add_conditional_edges("check_plan", route_after_check, routes("plan", "approval_gate"))
    graph.add_conditional_edges("approval_gate", route_after_gate, routes("execute"))
    graph.add_conditional_edges("execute", route_after_execute, routes("verdict"))
    graph.add_edge("verdict", "finish")
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=checkpointer, interrupt_after=list(interrupt_after) if interrupt_after else None)
