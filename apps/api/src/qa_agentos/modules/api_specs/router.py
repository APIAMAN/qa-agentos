"""API descriptions (OpenAPI) that test runs are planned from."""

from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Response, status
from qa_agentos.core.database import get_db
from qa_agentos.modules.api_specs.schemas import (
    ApiSpecCreate,
    ApiSpecListResponse,
    ApiSpecResponse,
    OperationListResponse,
)
from qa_agentos.modules.api_specs.service import ApiSpecsService, spec_response
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.auth.service import require_scope
from qa_agentos.modules.runs.service import resolve_project_id
from qa_agentos.modules.targets.router import NoEchoRoute
from sqlalchemy.ext.asyncio import AsyncSession

#: Validation errors must not repeat the document.
router = APIRouter(route_class=NoEchoRoute)


@router.post("", response_model=ApiSpecResponse, status_code=status.HTTP_201_CREATED)
async def create_api_spec(
    payload: ApiSpecCreate,
    response: Response,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("specs:write")),
) -> ApiSpecResponse:
    """Check and store a description. Answers 200 if the latest version already has this text."""
    spec, is_new = await ApiSpecsService.create(db, identity, await resolve_project_id(db, identity, x_project_id), payload)
    if not is_new:
        response.status_code = status.HTTP_200_OK
    return spec_response(spec)


@router.get("", response_model=ApiSpecListResponse)
async def list_api_specs(
    name: Optional[str] = Query(None, max_length=200),
    latest: bool = Query(True, description="Only the newest version of each name"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("specs:read")),
) -> ApiSpecListResponse:
    project_id = await resolve_project_id(db, identity, x_project_id)
    items, total = await ApiSpecsService.list(db, project_id, name, latest, limit, offset)
    return ApiSpecListResponse(items=[spec_response(s) for s in items], total=total, limit=limit, offset=offset)


@router.get("/{spec_id}", response_model=ApiSpecResponse)
async def get_api_spec(
    spec_id: uuid.UUID,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("specs:read")),
) -> ApiSpecResponse:
    return spec_response(await ApiSpecsService.get(db, await resolve_project_id(db, identity, x_project_id), spec_id))


@router.get("/{spec_id}/operations", response_model=OperationListResponse)
async def list_operations(
    spec_id: uuid.UUID,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("specs:read")),
) -> OperationListResponse:
    spec = await ApiSpecsService.get(db, await resolve_project_id(db, identity, x_project_id), spec_id)
    return OperationListResponse(items=await ApiSpecsService.operations(db, spec.id))
