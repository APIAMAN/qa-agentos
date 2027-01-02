from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict


class CaseResultStatus(StrEnum):
    """``CaseStatus`` of the execution contracts, plus ``pending``: no outcome was reported."""

    PENDING = "pending"
    PASSED = "passed"
    PASSED_WITH_REPAIR = "passed_with_repair"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"
    INCONCLUSIVE = "inconclusive"


class ExecutionView(BaseModel):
    """One start of the run's tests."""

    id: uuid.UUID
    attempt: int
    engine: str
    target_id: uuid.UUID
    target_name: str
    #: ``running``, ``completed``, ``failed``, ``timed_out``, ``cancelled``, or ``interrupted`` if the
    #: tests stopped without reporting an outcome.
    status: str
    #: ``passed``, ``failed``, ``inconclusive``, or null without an outcome.
    verdict: Optional[str]
    error: Optional[Dict[str, Any]]
    started_at: datetime
    finished_at: Optional[datetime]
    #: Number of cases per status; statuses that did not occur are left out.
    counts: Dict[str, int]


class CaseView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    case_id: str
    position: int
    title: str
    status: str
    duration_ms: Optional[int]
    failure: Optional[Dict[str, Any]]
    assertions: List[Dict[str, Any]]
    retries: int
    repairs: int


class TestResultsResponse(BaseModel):
    __test__ = False  # not a pytest class

    run_id: uuid.UUID
    #: Oldest first. Empty if the run has not started any tests.
    executions: List[ExecutionView]
    #: What the tests do not cover, and why.
    notes: List[str] = []
    #: Cases of the latest execution, in plan order.
    items: List[CaseView]
    total: int
    limit: int
    offset: int
