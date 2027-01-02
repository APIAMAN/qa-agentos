"""Test targets and their credentials. Everything is scoped to a project."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Mapping, Optional, Tuple

from pydantic import SecretStr, ValidationError
from qa_agentos.core.config import settings
from qa_agentos.core.errors import APIError, ConflictError, NotFoundError
from qa_agentos.execution_contracts import CredentialKind, ExecutionCredential, ExecutionLimits, TargetPolicy
from qa_agentos.models.domain import TargetCredential, TestTarget
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.targets.encryption import CredentialCipher, CredentialKeyError
from qa_agentos.modules.targets.schemas import (
    CredentialCreate,
    CredentialReplace,
    TargetCreate,
    TargetResponse,
    TargetUpdate,
    error_details,
)
from qa_agentos.runtime.events import utc_now
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

logger = get_logger(__name__)

#: An execution request cannot carry more.
MAX_CREDENTIALS = 20
_POLICY_FIELDS = ("allowed_origins", "allowed_methods", "allow_private_network", "allow_state_changes")


def _invalid(code: str, message: str, exc: ValidationError) -> APIError:
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    return APIError(status_code=422, code=code, message=message, details=error_details(errors))


def _checked(policy: Mapping[str, Any], limits: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    try:
        checked_policy = TargetPolicy.model_validate_json(json.dumps(policy))
        checked_limits = ExecutionLimits.model_validate_json(json.dumps(limits))
    except ValidationError as exc:
        raise _invalid("TARGET_INVALID", "The target's addresses, methods or limits are not valid", exc) from None
    if checked_policy.allow_private_network and not settings.ALLOW_PRIVATE_TARGETS:
        raise APIError(
            status_code=422,
            code="PRIVATE_TARGETS_DISABLED",
            message="This server does not allow targets on private addresses (ALLOW_PRIVATE_TARGETS)",
        )
    return checked_policy.model_dump(mode="json"), checked_limits.model_dump(mode="json")


def _cipher() -> CredentialCipher:
    try:
        return CredentialCipher(settings.TARGET_CREDENTIALS_KEY)
    except CredentialKeyError as exc:
        raise APIError(status_code=503, code="CREDENTIALS_NOT_CONFIGURED", message=str(exc)) from None


def _check_values(name: str, kind: str, origins: List[str], values: Mapping[str, SecretStr]) -> ExecutionCredential:
    try:
        return ExecutionCredential(
            name=name, kind=CredentialKind(kind), origins=tuple(origins), expires_at=utc_now(), values=dict(values)
        )
    except ValidationError as exc:
        raise _invalid("CREDENTIAL_INVALID", "The credential is not valid", exc) from None


def target_response(target: TestTarget) -> TargetResponse:
    return TargetResponse(
        id=target.id,
        project_id=target.project_id,
        name=target.name,
        environment=target.environment,
        description=target.description,
        **{field: target.policy[field] for field in _POLICY_FIELDS},
        limits=ExecutionLimits.model_validate(target.limits),
        is_active=target.is_active,
        created_at=target.created_at,
        updated_at=target.updated_at,
    )


class TargetsService:
    @staticmethod
    async def get(db: AsyncSession, project_id: uuid.UUID, target_id: uuid.UUID, *, lock: bool = False) -> TestTarget:
        stmt = select(TestTarget).where(TestTarget.id == target_id, TestTarget.project_id == project_id)
        if lock and db.bind and db.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        target = (await db.execute(stmt)).scalar_one_or_none()
        if target is None:
            raise NotFoundError(message=f"Target {target_id} not found in current project")
        return target

    @staticmethod
    async def list(
        db: AsyncSession, project_id: uuid.UUID, is_active: Optional[bool], limit: int, offset: int
    ) -> Tuple[List[TestTarget], int]:
        conditions = [TestTarget.project_id == project_id]
        if is_active is not None:
            conditions.append(TestTarget.is_active.is_(is_active))
        total = (await db.execute(select(func.count(TestTarget.id)).where(*conditions))).scalar_one()
        rows = await db.execute(
            select(TestTarget).where(*conditions).order_by(TestTarget.name, TestTarget.id).offset(offset).limit(limit)
        )
        return [*rows.scalars().all()], total

    @staticmethod
    async def create(db: AsyncSession, identity: Identity, project_id: uuid.UUID, payload: TargetCreate) -> TestTarget:
        policy, limits = _checked({field: getattr(payload, field) for field in _POLICY_FIELDS}, payload.limits)
        target = TestTarget(
            id=uuid.uuid4(),
            project_id=project_id,
            name=payload.name,
            environment=payload.environment,
            description=payload.description,
            policy=policy,
            limits=limits,
            is_active=True,
            created_by=identity.user_id,
        )
        db.add(target)
        await _commit_unique(db, f"A target named '{payload.name}' already exists")
        logger.info("Created test target", target_id=str(target.id), project_id=str(project_id))
        return target

    @staticmethod
    async def update(db: AsyncSession, project_id: uuid.UUID, target_id: uuid.UUID, payload: TargetUpdate) -> TestTarget:
        """Runs that wait for approval notice a changed policy and ask again (see the approval gate)."""
        target = await TargetsService.get(db, project_id, target_id, lock=True)
        changes = payload.model_dump(exclude_unset=True)
        if nulls := [field for field, value in changes.items() if value is None and field != "description"]:
            raise APIError(status_code=422, code="TARGET_INVALID", message=f"Cannot be null: {', '.join(nulls)}")
        disabling_only = set(changes) <= {"is_active", "name", "environment", "description"} and not changes.get("is_active")
        if not disabling_only:
            policy = {**target.policy, **{f: changes[f] for f in _POLICY_FIELDS if f in changes}}
            policy, limits = _checked(policy, {**target.limits, **changes.get("limits", {})})
            await TargetsService._check_credentials_fit(db, target_id, policy["allowed_origins"])
            target.policy, target.limits = policy, limits
        for field in ("name", "environment", "description", "is_active"):
            if field in changes:
                setattr(target, field, changes[field])
        await _commit_unique(db, f"A target named '{payload.name}' already exists")
        logger.info("Updated test target", target_id=str(target_id), fields=sorted(changes))
        return target

    @staticmethod
    async def _check_credentials_fit(db: AsyncSession, target_id: uuid.UUID, allowed: List[str]) -> None:
        rows = await db.execute(
            select(TargetCredential.name, TargetCredential.origins).where(TargetCredential.target_id == target_id)
        )
        if blocking := sorted(name for name, origins in rows if not set(allowed).issuperset(origins)):
            raise ConflictError(
                message=f"Credentials still use an address that would be removed: {', '.join(blocking)}. Delete them first."
            )


class CredentialsService:
    """Write-only: nothing here returns a credential's values."""

    @staticmethod
    async def list(db: AsyncSession, project_id: uuid.UUID, target_id: uuid.UUID) -> List[TargetCredential]:
        await TargetsService.get(db, project_id, target_id)
        rows = await db.execute(
            select(TargetCredential).where(TargetCredential.target_id == target_id).order_by(TargetCredential.name)
        )
        return [*rows.scalars().all()]

    @staticmethod
    async def _get(
        db: AsyncSession, project_id: uuid.UUID, target_id: uuid.UUID, credential_id: uuid.UUID
    ) -> TargetCredential:
        await TargetsService.get(db, project_id, target_id, lock=True)
        credential = (
            await db.execute(
                select(TargetCredential).where(TargetCredential.id == credential_id, TargetCredential.target_id == target_id)
            )
        ).scalar_one_or_none()
        if credential is None:
            raise NotFoundError(message=f"Credential {credential_id} not found for this target")
        return credential

    @staticmethod
    async def create(
        db: AsyncSession, identity: Identity, project_id: uuid.UUID, target_id: uuid.UUID, payload: CredentialCreate
    ) -> TargetCredential:
        target = await TargetsService.get(db, project_id, target_id, lock=True)
        allowed = target.policy["allowed_origins"]
        checked = _check_values(payload.name, payload.kind, payload.origins if payload.origins is not None else allowed, payload.values)
        if not set(allowed).issuperset(checked.origins):
            raise APIError(
                status_code=422, code="CREDENTIAL_INVALID", message="The credential may only be sent to addresses of the target"
            )
        count = (
            await db.execute(select(func.count(TargetCredential.id)).where(TargetCredential.target_id == target_id))
        ).scalar_one()
        if count >= MAX_CREDENTIALS:
            raise ConflictError(message=f"A target can have at most {MAX_CREDENTIALS} credentials")
        credential_id = uuid.uuid4()
        credential = TargetCredential(
            id=credential_id,
            target_id=target_id,
            name=checked.name,
            kind=checked.kind.value,
            origins=list(checked.origins),
            encrypted_values=_cipher().encrypt(target_id, credential_id, checked.values),
            created_by=identity.user_id,
        )
        db.add(credential)
        await _commit_unique(db, f"The target already has a credential named '{checked.name}'")
        logger.info("Stored target credential", target_id=str(target_id), credential_id=str(credential_id))
        return credential

    @staticmethod
    async def replace(
        db: AsyncSession, project_id: uuid.UUID, target_id: uuid.UUID, credential_id: uuid.UUID, payload: CredentialReplace
    ) -> TargetCredential:
        """New values only: another kind or address is another credential."""
        credential = await CredentialsService._get(db, project_id, target_id, credential_id)
        checked = _check_values(credential.name, credential.kind, credential.origins, payload.values)
        credential.encrypted_values = _cipher().encrypt(target_id, credential_id, checked.values)
        await db.commit()
        logger.info("Replaced target credential", target_id=str(target_id), credential_id=str(credential_id))
        return credential

    @staticmethod
    async def delete(db: AsyncSession, project_id: uuid.UUID, target_id: uuid.UUID, credential_id: uuid.UUID) -> None:
        credential = await CredentialsService._get(db, project_id, target_id, credential_id)
        await db.delete(credential)
        await db.commit()
        logger.info("Deleted target credential", target_id=str(target_id), credential_id=str(credential_id))


async def _commit_unique(db: AsyncSession, message: str) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ConflictError(message=message) from None
