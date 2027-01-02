"""Egress passes: signed, short-lived permission for one execution to reach the addresses of its policy.

The worker issues a pass and the runner shows it to the proxy. The runner cannot change it or make one,
because only the worker and the proxy have the key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, SecretStr, ValidationError

from qa_agentos.execution_contracts import TargetPolicy
from qa_agentos.execution_contracts.base import StrictModel

MIN_KEY_LENGTH = 32
#: The longest job (10 minutes) and some time to report it.
MAX_LIFETIME = timedelta(minutes=15)
_CONTEXT = b"qa-agentos egress pass v1\n"  # the key signs nothing else by accident


class EgressPassError(Exception):
    """The pass or the key cannot be used. Never contains either."""


class EgressPass(StrictModel):
    version: Literal[1] = 1
    execution_id: UUID
    policy: TargetPolicy
    expires_at: AwareDatetime


class PassSigner:
    def __init__(self, key: SecretStr | None) -> None:
        raw = (key.get_secret_value() if key else "").strip().encode("utf-8")
        if len(raw) < MIN_KEY_LENGTH:
            raise EgressPassError(f"EGRESS_PROXY_KEY must be set and have at least {MIN_KEY_LENGTH} characters.")
        self._key = raw

    def _signature(self, body: str) -> str:
        digest = hmac.new(self._key, _CONTEXT + body.encode("ascii"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

    def issue(self, execution_id: UUID, policy: TargetPolicy, expires_at: datetime) -> SecretStr:
        document = EgressPass(execution_id=execution_id, policy=policy, expires_at=expires_at).model_dump_json()
        body = base64.urlsafe_b64encode(document.encode("utf-8")).decode("ascii").rstrip("=")
        return SecretStr(f"{body}.{self._signature(body)}")

    def verify(self, token: str) -> EgressPass:
        body, _, signature = token.partition(".")
        if not token.isascii() or not hmac.compare_digest(self._signature(body), signature):
            raise EgressPassError("The pass is not valid.")
        try:
            checked = EgressPass.model_validate_json(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except (ValueError, ValidationError):
            raise EgressPassError("The pass is not valid.") from None
        left = checked.expires_at - datetime.now(timezone.utc)
        if left <= timedelta(0):
            raise EgressPassError("The pass has expired.")
        if left > MAX_LIFETIME:
            raise EgressPassError("The pass is valid for too long.")
        return checked
