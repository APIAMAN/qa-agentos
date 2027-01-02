"""Durable record of a test execution, written before the tests start.

After a crash it tells what may already have happened in the target. A read-only execution is started
again. One that may change data is never started twice: its outcome is unknown, so it is inconclusive.

The ``run_steps`` row is what recovery relies on. ``test_executions`` and ``test_case_results`` hold the
same facts for queries and reports, and are always written in the same transaction.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from qa_agentos.execution_contracts import ExecutionRequest, ExecutionResult, ExecutionStatus
from qa_agentos.models.domain import Run, RunStep, TestCaseResult, TestExecution
from qa_agentos.runtime.events import (
    TERMINAL_STATUSES,
    RunSupersededError,
    commit_and_publish,
    queue_step_event,
    utc_now,
)
from qa_agentos.runtime.guard import RunStoppedError
from qa_agentos.runtime.testruns.files import ExecutionFiles, record_files
from qa_agentos.runtime.testruns.verdict import build_report

STEP_TYPE = "test_execution"
RUNNING = "running"
PENDING = "pending"


async def lock_active_run(session: AsyncSession, run: Run, attempt: int) -> None:
    """Lock the run until the next commit and load its state. Refuses ended runs and stale attempts."""
    stmt = select(Run.status, Run.attempt).where(Run.id == run.id)
    if session.bind and session.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    status, current = (await session.execute(stmt)).one()
    run.status, run.attempt = status, current
    if status in TERMINAL_STATUSES:
        raise RunStoppedError(f"Run {run.id} ended ({status})")
    if (current or 1) > attempt:
        raise RunSupersededError(f"Run {run.id} is owned by attempt {current}; attempt {attempt} is stale.")


async def find_execution(session: AsyncSession, run_id: uuid.UUID) -> Optional[RunStep]:
    """The latest execution this run has started, whichever attempt started it."""
    stmt = (
        select(RunStep)
        .where(RunStep.run_id == run_id, RunStep.step_type == STEP_TYPE)
        .order_by(RunStep.attempt.desc(), RunStep.step_number.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


def recorded_request(step: RunStep) -> ExecutionRequest:
    """The recorded request, without its credentials."""
    return ExecutionRequest.from_json(json.dumps(step.input_data["request"]))


def recorded_result(step: RunStep) -> Optional[ExecutionResult]:
    """The saved outcome. ``None`` if the execution never reported one."""
    if not step.output_data:
        return None
    return ExecutionResult.from_json(json.dumps(step.output_data["result"]))


async def start_execution(
    session: AsyncSession,
    run: Run,
    request: ExecutionRequest,
    payload_hash: str,
    step_number: int,
    *,
    target_name: str,
    titles: Mapping[str, str],
) -> RunStep:
    """Save and publish that the tests are about to start. The caller holds the run lock.

    ``titles`` describes each planned case in one line.
    """
    values: Dict[str, Any] = {
        "input_data": {
            "payload_hash": payload_hash,
            "request": request.model_dump(mode="json", exclude={"credentials"}),
        },
        "status": "running",
        "error": None,
        "created_at": utc_now(),
    }
    step = (
        await session.execute(
            select(RunStep).where(
                RunStep.run_id == run.id, RunStep.step_number == step_number, RunStep.attempt == request.attempt
            )
        )
    ).scalar_one_or_none()
    if step is None:
        step = RunStep(
            id=uuid.uuid4(),
            run_id=run.id,
            step_number=step_number,
            step_type=STEP_TYPE,
            node=f"execute:{request.engine.value}",
            attempt=request.attempt,
            **values,
        )
        session.add(step)
    else:  # inline mode starts a read-only execution again under the same attempt
        for key, value in values.items():
            setattr(step, key, value)
    session.add(
        TestExecution(
            id=request.execution_id,
            project_id=run.project_id,
            run_id=run.id,
            attempt=request.attempt,
            engine=request.engine.value,
            target_id=request.target_id,
            target_name=target_name,
            status=RUNNING,
            started_at=values["created_at"],
        )
    )
    await session.flush()
    session.add_all(
        TestCaseResult(
            execution_id=request.execution_id,
            case_id=case_id,
            position=position,
            title=titles[case_id],
            status=PENDING,
            assertions=[],
            retries=0,
            repairs=0,
        )
        for position, case_id in enumerate(request.plan.case_ids, 1)
    )
    await session.flush()
    queue_step_event(session, step, run.project_id, "step.started")
    await commit_and_publish(session)
    return step


async def finish_execution(
    session: AsyncSession,
    run: Run,
    step: RunStep,
    attempt: int,
    *,
    result: Optional[ExecutionResult] = None,
    error: Optional[Dict[str, Any]] = None,
    files: Optional[ExecutionFiles] = None,
) -> None:
    """Save the outcome. Refused if the run ended or a newer attempt has taken over."""
    await lock_active_run(session, run, attempt)
    completed = result is not None and result.status is ExecutionStatus.COMPLETED
    if result is not None and result.error is not None:
        error = result.error.model_dump(mode="json")
    step.status = "succeeded" if completed else "failed"
    step.output_data = None if result is None else {"result": result.model_dump(mode="json")}
    if step.output_data is not None and files is not None:
        step.output_data["files"] = files.summary()
        record_files(session, run, files)
    step.error = error
    flag_modified(step, "error")
    step.finished_at = utc_now()
    step.latency_ms = max(0, int((step.finished_at - step.created_at).total_seconds() * 1000))
    await _save_results(session, step, result, error)
    await session.flush()
    queue_step_event(session, step, run.project_id, "step.completed" if completed else "step.failed")
    await commit_and_publish(session)


async def _save_results(
    session: AsyncSession, step: RunStep, result: Optional[ExecutionResult], error: Optional[Dict[str, Any]]
) -> None:
    request = recorded_request(step)
    execution = await session.get(TestExecution, request.execution_id, populate_existing=True)
    if execution is None:
        return  # started before these tables existed
    execution.status = result.status.value if result is not None else ExecutionStatus.FAILED.value
    execution.error = error
    execution.finished_at = step.finished_at
    if result is None:
        return  # no outcome for any case
    report = build_report(request, result)
    execution.verdict = report.verdict.value
    rows = await session.execute(select(TestCaseResult).where(TestCaseResult.execution_id == execution.id))
    cases = {case.case_id: case for case in report.cases}
    for row in rows.scalars():
        case = cases[row.case_id].model_dump(mode="json")
        for field in ("status", "duration_ms", "failure", "assertions", "retries", "repairs"):
            setattr(row, field, case[field])
