"""Control plane to runner: run this plan against this target."""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Annotated, Any, Dict, Mapping, Optional, Self, Tuple
from uuid import UUID

from pydantic import (
    AwareDatetime,
    Field,
    JsonValue,
    SecretStr,
    SerializationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from .base import Identifier, Sha256Hex, StrictModel, VersionedMessage, canonical_json
from .policy import TargetPolicy, canonical_origin

MAX_PLAN_BYTES = 1024 * 1024
MAX_CASES = 500
MAX_ARTIFACT_BYTES = 50 * 1024 * 1024  # the artifact store's limit

_REVEAL_SECRETS = "reveal_secrets"
_MASK = str(SecretStr("x"))


class Engine(StrEnum):
    HTTP = "http"
    BROWSER = "browser"


class TestPlan(StrictModel):
    """The tests to run. Each engine defines and validates its own ``body``."""

    __test__ = False  # not a pytest class

    format_version: Annotated[str, Field(pattern=r"^\d{1,4}\.\d{1,4}$")]
    #: Every case in ``body``. A completed result must report exactly these.
    case_ids: Annotated[Tuple[Identifier, ...], Field(min_length=1, max_length=MAX_CASES)]
    body: Dict[str, JsonValue]

    @model_validator(mode="after")
    def _check_plan(self) -> Self:
        if len(set(self.case_ids)) != len(self.case_ids):
            raise ValueError("case_ids must be unique")
        try:
            size = len(canonical_json(self.body))
        except (ValueError, RecursionError):
            raise ValueError("plan body must be plain JSON") from None
        if size > MAX_PLAN_BYTES:
            raise ValueError(f"plan body exceeds {MAX_PLAN_BYTES} bytes")
        return self


class ExecutionLimits(StrictModel):
    """The runner stops at these limits. The job limit stays below the tool and Hatchet timeouts."""

    action_timeout_ms: Annotated[int, Field(ge=100, le=60_000)] = 10_000
    case_timeout_ms: Annotated[int, Field(ge=100, le=300_000)] = 30_000
    job_timeout_ms: Annotated[int, Field(ge=1_000, le=600_000)] = 300_000
    max_response_bytes: Annotated[int, Field(ge=1_024, le=MAX_ARTIFACT_BYTES)] = 5 * 1024 * 1024
    max_artifact_bytes: Annotated[int, Field(ge=0, le=MAX_ARTIFACT_BYTES)] = MAX_ARTIFACT_BYTES
    max_total_artifact_bytes: Annotated[int, Field(ge=0, le=500 * 1024 * 1024)] = 200 * 1024 * 1024

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if not self.action_timeout_ms <= self.case_timeout_ms <= self.job_timeout_ms:
            raise ValueError("timeouts must satisfy action <= case <= job")
        return self


class CredentialKind(StrEnum):
    API_KEY = "api_key"
    BEARER = "bearer"
    BASIC = "basic"
    OAUTH2_CLIENT = "oauth2_client"
    LOGIN_FORM = "login_form"


_CREDENTIAL_FIELDS: Mapping[CredentialKind, frozenset[str]] = {
    CredentialKind.API_KEY: frozenset({"value"}),
    CredentialKind.BEARER: frozenset({"token"}),
    CredentialKind.BASIC: frozenset({"username", "password"}),
    CredentialKind.OAUTH2_CLIENT: frozenset({"client_id", "client_secret"}),
    CredentialKind.LOGIN_FORM: frozenset({"username", "password"}),
}


class ExecutionCredential(StrictModel):
    """A target credential. The plan refers to it by ``name`` and never contains its values."""

    name: Identifier
    kind: CredentialKind
    #: The only origins the runner may send it to.
    origins: Annotated[Tuple[str, ...], Field(min_length=1, max_length=20)]
    expires_at: AwareDatetime
    values: Dict[str, SecretStr]

    @field_validator("origins")
    @classmethod
    def _canonical_origins(cls, value: Tuple[str, ...]) -> Tuple[str, ...]:
        return tuple(sorted({canonical_origin(origin) for origin in value}))

    @model_validator(mode="after")
    def _check_values(self) -> Self:
        expected = _CREDENTIAL_FIELDS[self.kind]
        if set(self.values) != expected:
            raise ValueError(f"a {self.kind} credential needs exactly: {', '.join(sorted(expected))}")
        for secret in self.values.values():
            text = secret.get_secret_value()
            if not 0 < len(text) <= 8192 or re.search(r"[\x00-\x1f\x7f]", text):
                raise ValueError("credential values must be 1-8192 characters without control characters")
            if text == _MASK:
                raise ValueError("credential values are masked; send requests with to_json()")
        return self

    @field_serializer("values")
    def _serialize_values(self, values: Dict[str, SecretStr], info: SerializationInfo) -> Dict[str, str]:
        reveal = isinstance(info.context, dict) and info.context.get(_REVEAL_SECRETS) is True
        return {key: secret.get_secret_value() if reveal else _MASK for key, secret in values.items()}


class ApprovalReference(StrictModel):
    approval_id: UUID
    #: :func:`execution_payload_hash` of what the person approved.
    payload_hash: Sha256Hex


def execution_payload_hash(engine: Engine, target_id: UUID, plan: TestPlan, policy: TargetPolicy) -> str:
    """Identifies exactly what would run and where. Any change needs a new approval."""
    payload: Dict[str, Any] = {
        "engine": engine.value,
        "target_id": str(target_id),
        "plan": plan.model_dump(mode="json"),
        "target_policy": policy.model_dump(mode="json"),
    }
    return hashlib.sha256(canonical_json(payload).encode("ascii")).hexdigest()


class ExecutionRequest(StrictModel, VersionedMessage):
    execution_id: UUID
    run_id: UUID
    #: Run attempt that owns this execution. Events and results must repeat it.
    attempt: Annotated[int, Field(ge=1)]
    engine: Engine
    target_id: UUID
    plan: TestPlan
    target_policy: TargetPolicy
    limits: ExecutionLimits = ExecutionLimits()
    credentials: Annotated[Tuple[ExecutionCredential, ...], Field(max_length=20)] = ()
    approval: Optional[ApprovalReference] = None

    @model_validator(mode="after")
    def _check_request(self) -> Self:
        names = [credential.name for credential in self.credentials]
        if len(set(names)) != len(names):
            raise ValueError("credential names must be unique")
        allowed = set(self.target_policy.allowed_origins)
        if any(not allowed.issuperset(credential.origins) for credential in self.credentials):
            raise ValueError("credential origins must be part of target_policy.allowed_origins")
        if self.target_policy.allow_state_changes and self.approval is None:
            raise ValueError("an execution that may change data needs an approval")
        if self.approval is not None:
            actual = execution_payload_hash(self.engine, self.target_id, self.plan, self.target_policy)
            if self.approval.payload_hash != actual:
                raise ValueError("the approval is for a different plan, target or policy")
        return self

    def to_json(self) -> str:
        """Serialize for the runner, **with credential values**. Never log or store the result;
        ``model_dump`` and ``model_dump_json`` mask them."""
        return self.model_dump_json(context={_REVEAL_SECRETS: True})
