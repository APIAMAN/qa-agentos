"""Test targets and their write-only credentials."""

from __future__ import annotations

import uuid
from typing import Any, Callable, Coroutine, Optional

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from qa_agentos.core.database import get_db
from qa_agentos.core.errors import APIError
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.auth.service import require_scope
from qa_agentos.modules.runs.service import resolve_project_id
from qa_agentos.modules.targets.schemas import (
    CredentialCreate,
    CredentialListResponse,
    CredentialReplace,
    CredentialResponse,
    TargetCreate,
    TargetListResponse,
    TargetResponse,
    TargetUpdate,
    error_details,
)
from qa_agentos.modules.targets.service import CredentialsService, TargetsService, target_response
from sqlalchemy.ext.asyncio import AsyncSession


class NoEchoRoute(APIRoute):
    """FastAPI's validation errors repeat the rejected input. Here that could be a password."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                details = error_details(exc.errors())
            raise APIError(status_code=422, code="REQUEST_INVALID", message="The request is not valid", details=details)

        return handle


router = APIRouter(route_class=NoEchoRoute)


async def _project(
    x_project_id: Optional[uuid.UUID], db: AsyncSession, identity: Identity
) -> uuid.UUID:
    return await resolve_project_id(db, identity, x_project_id)


@router.get("", response_model=TargetListResponse)
async def list_targets(
    is_active: Optional[bool] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("targets:read")),
) -> TargetListResponse:
    items, total = await TargetsService.list(db, await _project(x_project_id, db, identity), is_active, limit, offset)
    return TargetListResponse(items=[target_response(t) for t in items], total=total, limit=limit, offset=offset)


@router.post("", response_model=TargetResponse, status_code=status.HTTP_201_CREATED)
async def create_target(
    payload: TargetCreate,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("targets:write")),
) -> TargetResponse:
    return target_response(await TargetsService.create(db, identity, await _project(x_project_id, db, identity), payload))


@router.get("/{target_id}", response_model=TargetResponse)
async def get_target(
    target_id: uuid.UUID,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("targets:read")),
) -> TargetResponse:
    return target_response(await TargetsService.get(db, await _project(x_project_id, db, identity), target_id))


@router.patch("/{target_id}", response_model=TargetResponse)
async def update_target(
    target_id: uuid.UUID,
    payload: TargetUpdate,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("targets:write")),
) -> TargetResponse:
    """Change or disable a target. Targets cannot be deleted, because old runs refer to them."""
    return target_response(await TargetsService.update(db, await _project(x_project_id, db, identity), target_id, payload))


@router.get("/{target_id}/credentials", response_model=CredentialListResponse)
async def list_credentials(
    target_id: uuid.UUID,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("targets:read")),
) -> CredentialListResponse:
    items = await CredentialsService.list(db, await _project(x_project_id, db, identity), target_id)
    return CredentialListResponse(items=[CredentialResponse.model_validate(c) for c in items])


@router.post("/{target_id}/credentials", response_model=CredentialResponse, status_code=status.HTTP_201_CREATED)
async def create_credential(
    target_id: uuid.UUID,
    payload: CredentialCreate,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("credentials:write")),
) -> CredentialResponse:
    project_id = await _project(x_project_id, db, identity)
    return CredentialResponse.model_validate(await CredentialsService.create(db, identity, project_id, target_id, payload))


@router.put("/{target_id}/credentials/{credential_id}", response_model=CredentialResponse)
async def replace_credential(
    target_id: uuid.UUID,
    credential_id: uuid.UUID,
    payload: CredentialReplace,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("credentials:write")),
) -> CredentialResponse:
    project_id = await _project(x_project_id, db, identity)
    return CredentialResponse.model_validate(
        await CredentialsService.replace(db, project_id, target_id, credential_id, payload)
    )


@router.delete("/{target_id}/credentials/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credential(
    target_id: uuid.UUID,
    credential_id: uuid.UUID,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("credentials:write")),
) -> None:
    await CredentialsService.delete(db, await _project(x_project_id, db, identity), target_id, credential_id)
