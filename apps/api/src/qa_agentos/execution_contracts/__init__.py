"""Versioned contracts between the control plane and the test runners (HTTP and browser).

The runner images copy this folder on its own, so it may import only the standard library, pydantic
and itself (relative imports). ``tests/test_execution_contracts.py`` checks this.

Compatibility (``schema_version`` is ``MAJOR.MINOR``):

- ``ExecutionRequest`` and ``TargetPolicy`` fail closed: a newer minor version or an unknown field is
  refused, because a runner that ignored it could ignore a restriction. Upgrade the runners first.
- ``ExecutionEvent`` and ``ExecutionResult`` accept newer minor versions and ignore unknown fields.
- A minor version may only add optional fields. Anything else, including a new enum value, needs a
  new major version, and other major versions are always refused.
"""

from .base import SCHEMA_VERSION, ContractError, ContractErrorCode
from .policy import HttpMethod, TargetPolicy
from .request import (
    ApprovalReference,
    CredentialKind,
    Engine,
    ExecutionCredential,
    ExecutionLimits,
    ExecutionRequest,
    TestPlan,
    execution_payload_hash,
)
from .result import (
    ArtifactReference,
    ArtifactType,
    AssertionResult,
    CaseFailure,
    CaseResult,
    CaseStatus,
    EventType,
    ExecutionError,
    ExecutionEvent,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
)

__all__ = [
    "SCHEMA_VERSION",
    "ApprovalReference",
    "ArtifactReference",
    "ArtifactType",
    "AssertionResult",
    "CaseFailure",
    "CaseResult",
    "CaseStatus",
    "ContractError",
    "ContractErrorCode",
    "CredentialKind",
    "Engine",
    "EventType",
    "ExecutionCredential",
    "ExecutionError",
    "ExecutionEvent",
    "ExecutionLimits",
    "ExecutionRequest",
    "ExecutionResult",
    "ExecutionStatus",
    "FailureCategory",
    "HttpMethod",
    "TargetPolicy",
    "TestPlan",
    "execution_payload_hash",
]
