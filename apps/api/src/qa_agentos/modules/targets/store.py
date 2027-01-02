"""Gives test runs their target and, just before the tests start, its decrypted credentials."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Mapping, Optional, Tuple

from pydantic import SecretStr, ValidationError
from qa_agentos.core.config import settings
from qa_agentos.execution_contracts import CredentialKind, ExecutionCredential, ExecutionLimits, TargetPolicy
from qa_agentos.models.domain import TargetCredential, TestTarget
from qa_agentos.modules.targets.encryption import CredentialCipher, CredentialDecryptionError, CredentialKeyError
from qa_agentos.runtime import testruns
from qa_agentos.runtime.testruns import CredentialInfo, CredentialsUnavailableError, TargetUnavailableError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

TARGET_INPUT = "target_id"


class DatabaseTargetStore:
    """Without arguments it follows the server's settings."""

    def __init__(self, *, keys: Optional[SecretStr] = None, allow_private: Optional[bool] = None) -> None:
        self._keys = keys
        self._allow_private = allow_private

    async def load_target(
        self, session: AsyncSession, project_id: uuid.UUID, input_payload: Mapping[str, Any]
    ) -> testruns.TestTarget:
        try:
            target_id = uuid.UUID(str(input_payload[TARGET_INPUT]))
        except (KeyError, ValueError):
            raise TargetUnavailableError(f"The run's input needs a '{TARGET_INPUT}'.") from None
        # Columns, not the entity: the session may still hold an older copy of it.
        row = (
            await session.execute(
                select(TestTarget.name, TestTarget.policy, TestTarget.limits, TestTarget.is_active).where(
                    TestTarget.id == target_id, TestTarget.project_id == project_id
                )
            )
        ).one_or_none()
        if row is None:
            raise TargetUnavailableError(f"Target {target_id} does not exist in this project.")
        if not row.is_active:
            raise TargetUnavailableError(f"Target '{row.name}' is disabled.")
        try:
            policy = TargetPolicy.model_validate_json(json.dumps(row.policy))
            limits = ExecutionLimits.model_validate_json(json.dumps(row.limits))
        except ValidationError:
            raise TargetUnavailableError(f"The settings of target '{row.name}' are no longer valid.") from None
        allow_private = settings.ALLOW_PRIVATE_TARGETS if self._allow_private is None else self._allow_private
        if policy.allow_private_network and not allow_private:
            raise TargetUnavailableError(f"Target '{row.name}' uses private addresses, which this server does not allow.")
        credentials = await session.execute(
            select(TargetCredential.name, TargetCredential.kind, TargetCredential.origins)
            .where(TargetCredential.target_id == target_id)
            .order_by(TargetCredential.name)
        )
        return testruns.TestTarget(
            target_id=target_id,
            name=row.name,
            policy=policy,
            limits=limits,
            credentials=tuple(
                CredentialInfo(name=c.name, kind=CredentialKind(c.kind), origins=tuple(c.origins)) for c in credentials
            ),
        )

    async def load_credentials(
        self, session: AsyncSession, target_id: uuid.UUID, expires_at: datetime
    ) -> Tuple[ExecutionCredential, ...]:
        rows = (
            await session.execute(
                select(
                    TargetCredential.id,
                    TargetCredential.name,
                    TargetCredential.kind,
                    TargetCredential.origins,
                    TargetCredential.encrypted_values,
                )
                .where(TargetCredential.target_id == target_id)
                .order_by(TargetCredential.name)
            )
        ).all()
        if not rows:
            return ()
        try:
            cipher = CredentialCipher(self._keys or settings.TARGET_CREDENTIALS_KEY)
        except CredentialKeyError as exc:
            raise CredentialsUnavailableError(str(exc)) from None
        loaded = []
        for row in rows:
            try:
                loaded.append(
                    ExecutionCredential(
                        name=row.name,
                        kind=CredentialKind(row.kind),
                        origins=tuple(row.origins),
                        expires_at=expires_at,
                        values=cipher.decrypt(target_id, row.id, row.encrypted_values),
                    )
                )
            except CredentialDecryptionError as exc:
                raise CredentialsUnavailableError(f"Credential '{row.name}' cannot be used. {exc}") from None
            except ValidationError:
                raise CredentialsUnavailableError(f"Credential '{row.name}' is no longer valid.") from None
        return tuple(loaded)
