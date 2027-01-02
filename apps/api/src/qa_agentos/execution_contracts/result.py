"""Runner to control plane: progress events and the final result.

The runner reports what happened to each case. The control plane decides the verdict of the run.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, FrozenSet, List, Optional, Self, Tuple
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .base import ContractError, ContractErrorCode, Identifier, Sha256Hex, ShortText, TolerantModel, VersionedMessage
from .request import MAX_ARTIFACT_BYTES, MAX_CASES, Engine, ExecutionRequest

_EXECUTABLE_SUFFIXES = (".exe", ".bat", ".cmd", ".sh", ".ps1", ".dll", ".so", ".dylib", ".com", ".vbs")

DurationMs = Annotated[int, Field(ge=0)]


class CaseStatus(StrEnum):
    PASSED = "passed"
    PASSED_WITH_REPAIR = "passed_with_repair"
    FAILED = "failed"  # the target did not behave as expected
    ERROR = "error"  # the test could not be carried out
    SKIPPED = "skipped"
    INCONCLUSIVE = "inconclusive"  # unknown, e.g. interrupted after a change may have been made


class FailureCategory(StrEnum):
    ASSERTION = "assertion"
    LOCATOR = "locator"
    TIMEOUT = "timeout"
    NAVIGATION = "navigation"
    PAGE_CRASH = "page_crash"
    NETWORK = "network"
    AUTHENTICATION = "authentication"
    POLICY_BLOCK = "policy_block"
    INTERNAL = "internal"


# These say nothing about the target's behaviour, so they can never make a case "failed".
_NOT_A_TEST_FAILURE: FrozenSet[FailureCategory] = frozenset(
    {FailureCategory.NETWORK, FailureCategory.POLICY_BLOCK, FailureCategory.INTERNAL}
)


class EventType(StrEnum):
    EXECUTION_STARTED = "execution_started"
    CASE_STARTED = "case_started"
    CASE_FINISHED = "case_finished"
    HEARTBEAT = "heartbeat"


class ExecutionEvent(TolerantModel, VersionedMessage):
    accept_newer_minor: ClassVar[bool] = True

    execution_id: UUID
    attempt: Annotated[int, Field(ge=1)]
    #: Starts at 1 and grows by 1, so a lost or repeated event is visible.
    sequence: Annotated[int, Field(ge=1)]
    occurred_at: AwareDatetime
    type: EventType
    case_id: Optional[Identifier] = None
    case_status: Optional[CaseStatus] = None

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        if (self.case_id is not None) != (self.type in (EventType.CASE_STARTED, EventType.CASE_FINISHED)):
            raise ValueError("case_id belongs to case events only, and they need it")
        if (self.case_status is not None) != (self.type is EventType.CASE_FINISHED):
            raise ValueError("case_status belongs to case_finished only, and it needs one")
        return self


class ArtifactType(StrEnum):
    SCREENSHOT = "screenshot"
    TRACE = "trace"
    VIDEO = "video"
    LOG = "log"
    JSON = "json"
    TEXT = "text"


class ArtifactReference(TolerantModel):
    """Describes a file the control plane collects, checks against ``sha256`` and stores."""

    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$")]
    artifact_type: ArtifactType
    content_type: Annotated[str, Field(max_length=100, pattern=r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")]
    size_bytes: Annotated[int, Field(ge=0, le=MAX_ARTIFACT_BYTES)]
    sha256: Sha256Hex
    #: May contain cookies or typed values: never embedded in reports. Always true for trace and video.
    sensitive: bool
    case_id: Optional[Identifier] = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if ".." in value or value.lower().endswith(_EXECUTABLE_SUFFIXES):
            raise ValueError("artifact name is not allowed")
        return value

    @model_validator(mode="after")
    def _check_sensitive(self) -> Self:
        if self.artifact_type in (ArtifactType.TRACE, ArtifactType.VIDEO) and not self.sensitive:
            raise ValueError("traces and videos must be marked sensitive")
        return self


class AssertionResult(TolerantModel):
    assertion_id: Identifier
    passed: bool
    message: ShortText = ""


class CaseFailure(TolerantModel):
    category: FailureCategory
    message: ShortText


class CaseResult(TolerantModel):
    case_id: Identifier
    status: CaseStatus
    duration_ms: DurationMs
    assertions: Annotated[Tuple[AssertionResult, ...], Field(max_length=200)] = ()
    failure: Optional[CaseFailure] = None
    #: Requests repeated after a connection failure.
    retries: Annotated[int, Field(ge=0)] = 0
    #: Action locators replaced so that the case could continue.
    repairs: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def _check_status(self) -> Self:
        all_passed = all(assertion.passed for assertion in self.assertions)
        if self.status in (CaseStatus.PASSED, CaseStatus.PASSED_WITH_REPAIR):
            if not self.assertions or not all_passed or self.failure is not None:
                raise ValueError("a passed case needs at least one assertion, all passed, and no failure")
            if (self.repairs > 0) != (self.status is CaseStatus.PASSED_WITH_REPAIR):
                raise ValueError("a repaired case must be passed_with_repair, and only a repaired one")
        elif self.status is CaseStatus.SKIPPED:
            if self.assertions:
                raise ValueError("a skipped case has no assertions")
        elif self.failure is None:
            raise ValueError(f"case status {self.status} needs a failure")
        elif self.status is CaseStatus.FAILED and self.failure.category in _NOT_A_TEST_FAILURE:
            raise ValueError(f"failure category {self.failure.category} is an error, not a failed test")
        if self.failure is not None and self.failure.category is FailureCategory.ASSERTION and all_passed:
            raise ValueError("an assertion failure needs a failed assertion")
        return self


class ExecutionStatus(StrEnum):
    COMPLETED = "completed"  # every case was handled; says nothing about whether they passed
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class ExecutionError(TolerantModel):
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,99}$")]
    message: ShortText


class ExecutionResult(TolerantModel, VersionedMessage):
    accept_newer_minor: ClassVar[bool] = True

    execution_id: UUID
    attempt: Annotated[int, Field(ge=1)]
    engine: Engine
    status: ExecutionStatus
    started_at: AwareDatetime
    finished_at: AwareDatetime
    cases: Annotated[Tuple[CaseResult, ...], Field(max_length=MAX_CASES)] = ()
    artifacts: Annotated[Tuple[ArtifactReference, ...], Field(max_length=2000)] = ()
    error: Optional[ExecutionError] = None

    @model_validator(mode="after")
    def _check_result(self) -> Self:
        if self.finished_at < self.started_at:
            raise ValueError("finished_at is before started_at")
        if (self.error is None) != (self.status is ExecutionStatus.COMPLETED):
            raise ValueError("error belongs to every status except completed")
        if self.status is ExecutionStatus.COMPLETED and not self.cases:
            raise ValueError("a completed execution needs case results")
        case_ids = {case.case_id for case in self.cases}
        if len(case_ids) != len(self.cases):
            raise ValueError("case results must be unique")
        if len({artifact.name for artifact in self.artifacts}) != len(self.artifacts):
            raise ValueError("artifact names must be unique")
        if self.engine is not Engine.BROWSER and any(case.repairs for case in self.cases):
            raise ValueError("only the browser engine repairs locators")
        return self

    def check_against(self, request: ExecutionRequest) -> None:
        """Raise :class:`ContractError` unless this result answers ``request``.

        Call it before trusting a result: a missing case must never look like a pass.
        """
        problems: List[str] = []
        if (self.execution_id, self.attempt, self.engine) != (request.execution_id, request.attempt, request.engine):
            problems.append("execution_id, attempt or engine differs from the request")
        planned = set(request.plan.case_ids)
        reported = {case.case_id for case in self.cases}
        if not planned.issuperset(reported):
            problems.append("a case was reported that is not in the plan")
        if self.status is ExecutionStatus.COMPLETED and reported != planned:
            problems.append("a completed execution must report every planned case")
        if any(a.case_id is not None and a.case_id not in planned for a in self.artifacts):
            problems.append("an artifact belongs to a case that is not in the plan")
        if any(a.size_bytes > request.limits.max_artifact_bytes for a in self.artifacts):
            problems.append("an artifact exceeds max_artifact_bytes")
        if sum(a.size_bytes for a in self.artifacts) > request.limits.max_total_artifact_bytes:
            problems.append("the artifacts exceed max_total_artifact_bytes")
        if problems:
            raise ContractError(
                ContractErrorCode.RESULT_MISMATCH, "; ".join(problems), [{"path": "/", "message": p} for p in problems]
            )
