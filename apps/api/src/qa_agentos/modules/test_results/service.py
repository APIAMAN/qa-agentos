"""Reads the stored results of test runs."""

from __future__ import annotations

import uuid
from typing import Dict, List, Optional, Tuple

from qa_agentos.models.domain import Run, TestCaseResult, TestExecution
from qa_agentos.modules.test_results.schemas import CaseResultStatus, CaseView, ExecutionView
from qa_agentos.runtime.events import TERMINAL_STATUSES
from qa_agentos.runtime.testruns.records import find_execution
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

RUNNING = "running"
INTERRUPTED = "interrupted"


async def load_executions(db: AsyncSession, run: Run) -> List[ExecutionView]:
    """Every execution of the run, oldest first. The caller has checked access to the run."""
    rows = (
        (
            await db.execute(
                select(TestExecution)
                .where(TestExecution.run_id == run.id)
                .order_by(TestExecution.attempt, TestExecution.started_at, TestExecution.id)
            )
        )
        .scalars()
        .all()
    )
    counts: Dict[uuid.UUID, Dict[str, int]] = {row.id: {} for row in rows}
    grouped = await db.execute(
        select(TestCaseResult.execution_id, TestCaseResult.status, func.count())
        .where(TestCaseResult.execution_id.in_(counts))
        .group_by(TestCaseResult.execution_id, TestCaseResult.status)
    )
    for execution_id, status, number in grouped.all():
        counts[execution_id][status] = number

    def status_of(row: TestExecution) -> str:
        # A crashed or cancelled execution cannot report its end, so its row still says "running".
        active = row is rows[-1] and run.status not in TERMINAL_STATUSES and (run.attempt or 1) <= row.attempt
        return INTERRUPTED if row.status == RUNNING and not active else row.status

    return [
        ExecutionView(
            id=row.id,
            attempt=row.attempt,
            engine=row.engine,
            target_id=row.target_id,
            target_name=row.target_name,
            status=status_of(row),
            verdict=row.verdict,
            error=row.error,
            started_at=row.started_at,
            finished_at=row.finished_at,
            counts={status.value: n for status in CaseResultStatus if (n := counts[row.id].get(status.value))},
        )
        for row in rows
    ]


async def load_notes(db: AsyncSession, run_id: uuid.UUID) -> List[str]:
    """What the plan says it leaves out. Only engines that write such notes have them."""
    step = await find_execution(db, run_id)
    notes = step.input_data["request"]["plan"]["body"].get("notes") if step is not None else None
    return [str(note) for note in notes] if isinstance(notes, list) else []


async def load_cases(
    db: AsyncSession,
    execution_id: uuid.UUID,
    *,
    status: Optional[CaseResultStatus] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> Tuple[List[CaseView], int]:
    """Cases in plan order and how many match."""
    conditions = [TestCaseResult.execution_id == execution_id]
    if status is not None:
        conditions.append(TestCaseResult.status == status.value)
    total = (await db.execute(select(func.count()).select_from(TestCaseResult).where(*conditions))).scalar_one()
    rows = await db.execute(
        select(TestCaseResult).where(*conditions).order_by(TestCaseResult.position).offset(offset).limit(limit)
    )
    return [CaseView.model_validate(row) for row in rows.scalars()], total
