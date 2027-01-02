"""Decides what a test run found. Plain code: the model never judges the results."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict

from qa_agentos.execution_contracts import (
    CaseFailure,
    CaseResult,
    CaseStatus,
    Engine,
    ExecutionError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
)


class Verdict(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"


class TestRunReport(BaseModel):
    """Output of a test run."""

    __test__ = False  # not a pytest class

    model_config = ConfigDict(extra="forbid", frozen=True)

    report_version: Literal["1.0"] = "1.0"
    verdict: Verdict
    summary: str
    engine: Engine
    target_id: uuid.UUID
    execution_id: uuid.UUID
    execution_status: ExecutionStatus
    execution_error: Optional[ExecutionError] = None
    approval_id: Optional[uuid.UUID] = None
    #: Number of cases per status; statuses that did not occur are left out.
    counts: Dict[CaseStatus, int]
    #: One entry per planned case, in plan order.
    cases: List[CaseResult]


_PASSED = (CaseStatus.PASSED, CaseStatus.PASSED_WITH_REPAIR)


def inconclusive_case(case_id: str, message: str) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        status=CaseStatus.INCONCLUSIVE,
        duration_ms=0,
        failure=CaseFailure(category=FailureCategory.INTERNAL, message=message),
    )


def unknown_result(
    request: ExecutionRequest, status: ExecutionStatus, code: str, message: str, started_at: datetime, now: datetime
) -> ExecutionResult:
    """Result of an execution whose outcome nobody reported."""
    return ExecutionResult(
        execution_id=request.execution_id,
        attempt=request.attempt,
        engine=request.engine,
        status=status,
        started_at=min(started_at, now),
        finished_at=now,
        error=ExecutionError(code=code, message=message[:2000]),
    )


def build_report(request: ExecutionRequest, result: ExecutionResult) -> TestRunReport:
    """``failed`` if any case failed; ``passed`` only if every planned case ran and passed."""
    reported = {case.case_id: case for case in result.cases}
    reason = result.error.message if result.error else "The runner did not report this case."
    cases = [reported.get(case_id) or inconclusive_case(case_id, reason) for case_id in request.plan.case_ids]
    counts = {status: n for status in CaseStatus if (n := sum(case.status is status for case in cases))}

    if CaseStatus.FAILED in counts:
        verdict = Verdict.FAILED
    elif result.status is ExecutionStatus.COMPLETED and all(case.status in _PASSED for case in cases):
        verdict = Verdict.PASSED
    else:
        verdict = Verdict.INCONCLUSIVE

    parts = ", ".join(f"{n} {status.value.replace('_', ' ')}" for status, n in counts.items())
    summary = f"{verdict.value.capitalize()}: {len(cases)} test case{'s' if len(cases) != 1 else ''} ({parts})."
    if result.error:
        summary += f" {result.error.message}"
    return TestRunReport(
        verdict=verdict,
        summary=summary,
        engine=request.engine,
        target_id=request.target_id,
        execution_id=request.execution_id,
        execution_status=result.status,
        execution_error=result.error,
        approval_id=request.approval.approval_id if request.approval else None,
        counts=counts,
        cases=cases,
    )
