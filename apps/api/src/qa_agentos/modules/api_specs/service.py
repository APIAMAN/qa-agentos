"""Stores API descriptions as immutable versions. Everything is scoped to a project."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import List, Optional, Tuple

from qa_agentos.core.errors import APIError, ConflictError, NotFoundError
from qa_agentos.models.domain import ApiOperation, ApiSpec
from qa_agentos.modules.api_specs.openapi import ApiDescription, Operation, parse_openapi
from qa_agentos.modules.api_specs.problems import SpecInvalidError
from qa_agentos.modules.api_specs.schemas import ApiSpecCreate, ApiSpecResponse
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.runtime.events import utc_now
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

logger = get_logger(__name__)


def spec_response(spec: ApiSpec) -> ApiSpecResponse:
    return ApiSpecResponse(
        **{
            field: getattr(spec, field)
            for field in (
                "id", "project_id", "name", "version", "title", "api_version", "openapi_version",
                "content_hash", "operation_count", "created_at",
            )
        },
        servers=spec.definition["servers"],
        security_schemes=sorted(spec.definition["security_schemes"]),
        warnings=spec.definition["warnings"],
    )  # fmt: skip


class ApiSpecsService:
    @staticmethod
    async def create(
        db: AsyncSession, identity: Identity, project_id: uuid.UUID, payload: ApiSpecCreate
    ) -> Tuple[ApiSpec, bool]:
        """The stored version and whether it is new. The same text as the latest version is not stored again."""
        content_hash = hashlib.sha256(payload.document.encode("utf-8", "surrogatepass")).hexdigest()
        latest = (
            await db.execute(
                select(ApiSpec)
                .where(ApiSpec.project_id == project_id, ApiSpec.name == payload.name)
                .order_by(ApiSpec.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest is not None and latest.content_hash == content_hash:
            return latest, False
        try:
            api = await asyncio.to_thread(parse_openapi, payload.document)
        except SpecInvalidError as exc:
            raise APIError(
                status_code=422,
                code="API_SPEC_INVALID",
                message="The API description cannot be used",
                details=[problem.model_dump() for problem in exc.problems],
            ) from None
        spec = ApiSpec(
            id=uuid.uuid4(),
            project_id=project_id,
            name=payload.name,
            version=latest.version + 1 if latest else 1,
            title=api.title,
            api_version=api.api_version,
            openapi_version=api.openapi_version,
            content_hash=content_hash,
            definition=api.model_dump(mode="json", exclude={"operations", "schemas"}),
            schemas=api.schemas,
            operation_count=len(api.operations),
            created_by=identity.user_id,
            created_at=utc_now(),
        )
        db.add(spec)
        try:
            await db.flush()
            db.add_all(
                ApiOperation(
                    spec_id=spec.id, operation_id=operation.operation_id, position=position, method=operation.method,
                    path=operation.path, summary=operation.summary, definition=operation.model_dump(mode="json"),
                )
                for position, operation in enumerate(api.operations, 1)
            )  # fmt: skip
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise ConflictError(message=f"Another version of '{payload.name}' was uploaded at the same time. Try again.") from None
        logger.info("Stored API description", spec_id=str(spec.id), version=spec.version, operations=spec.operation_count)
        return spec, True

    @staticmethod
    async def get(db: AsyncSession, project_id: uuid.UUID, spec_id: uuid.UUID) -> ApiSpec:
        spec = (
            await db.execute(select(ApiSpec).where(ApiSpec.id == spec_id, ApiSpec.project_id == project_id))
        ).scalar_one_or_none()
        if spec is None:
            raise NotFoundError(message=f"API description {spec_id} not found in current project")
        return spec

    @staticmethod
    async def list(
        db: AsyncSession, project_id: uuid.UUID, name: Optional[str], latest_only: bool, limit: int, offset: int
    ) -> Tuple[List[ApiSpec], int]:
        conditions = [ApiSpec.project_id == project_id]
        if name is not None:
            conditions.append(ApiSpec.name == name)
        if latest_only:
            newest = select(ApiSpec.name, func.max(ApiSpec.version).label("version")).where(*conditions).group_by(ApiSpec.name).subquery()
            source = select(ApiSpec).join(newest, (ApiSpec.name == newest.c.name) & (ApiSpec.version == newest.c.version))
        else:
            source = select(ApiSpec)
        source = source.where(*conditions)
        total = (await db.execute(select(func.count()).select_from(source.subquery()))).scalar_one()
        rows = await db.execute(source.order_by(ApiSpec.name, ApiSpec.version.desc()).offset(offset).limit(limit))
        return [*rows.scalars().all()], total

    @staticmethod
    async def operations(db: AsyncSession, spec_id: uuid.UUID) -> List[Operation]:
        """The caller has checked access to the description."""
        rows = await db.execute(
            select(ApiOperation.definition).where(ApiOperation.spec_id == spec_id).order_by(ApiOperation.position)
        )
        return [Operation.model_validate(definition) for definition in rows.scalars()]

    @staticmethod
    async def load(db: AsyncSession, project_id: uuid.UUID, spec_id: uuid.UUID) -> ApiDescription:
        spec = await ApiSpecsService.get(db, project_id, spec_id)
        schemas = (await db.execute(select(ApiSpec.schemas).where(ApiSpec.id == spec.id))).scalar_one()
        return ApiDescription(**spec.definition, schemas=schemas, operations=await ApiSpecsService.operations(db, spec_id))
