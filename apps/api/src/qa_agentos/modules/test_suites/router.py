"""Saved test suites: run the same tests again without a model."""

from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Response, status
from qa_agentos.core.database import get_db
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.auth.service import require_scope
from qa_agentos.modules.runs.dispatcher import RunDispatcher, get_dispatcher
from qa_agentos.modules.runs.schemas import RunResponse
from qa_agentos.modules.runs.service import resolve_project_id
from qa_agentos.modules.test_suites.schemas import (
    SuiteRunCreate,
    TestSuiteCreate,
    TestSuiteDetail,
    TestSuiteListResponse,
    TestSuiteResponse,
)
from qa_agentos.modules.test_suites.service import TestSuitesService
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


@router.post("", response_model=TestSuiteResponse, status_code=status.HTTP_201_CREATED)
async def create_test_suite(
    payload: TestSuiteCreate,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("suites:write")),
) -> TestSuiteResponse:
    """Save the tests of a run."""
    project_id = await resolve_project_id(db, identity, x_project_id)
    return TestSuiteResponse.model_validate(await TestSuitesService.create(db, identity, project_id, payload))


@router.get("", response_model=TestSuiteListResponse)
async def list_test_suites(
    name: Optional[str] = Query(None, max_length=200),
    latest: bool = Query(True, description="Only the newest version of each name"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("suites:read")),
) -> TestSuiteListResponse:
    project_id = await resolve_project_id(db, identity, x_project_id)
    items, total = await TestSuitesService.list(db, project_id, name, latest, limit, offset)
    return TestSuiteListResponse(
        items=[TestSuiteResponse.model_validate(s) for s in items], total=total, limit=limit, offset=offset
    )


@router.get("/{suite_id}", response_model=TestSuiteDetail)
async def get_test_suite(
    suite_id: uuid.UUID,
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("suites:read")),
) -> TestSuiteDetail:
    suite = await TestSuitesService.get(db, await resolve_project_id(db, identity, x_project_id), suite_id)
    shown = TestSuiteResponse.model_validate(suite)
    return TestSuiteDetail(**shown.model_dump(), cases=await TestSuitesService.cases(db, suite_id))


@router.post("/{suite_id}/runs", response_model=RunResponse, status_code=status.HTTP_202_ACCEPTED)
async def run_test_suite(
    suite_id: uuid.UUID,
    payload: SuiteRunCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("runs:create")),
    dispatcher: RunDispatcher = Depends(get_dispatcher),
) -> RunResponse:
    """Start the suite. It needs a new approval if the target allows changes."""
    suite = await TestSuitesService.get(db, await resolve_project_id(db, identity, x_project_id), suite_id)
    run, is_existing = await TestSuitesService.start(db, identity, suite, payload, idempotency_key, dispatcher)
    if is_existing:
        response.status_code = status.HTTP_200_OK
    return RunResponse.model_validate(run)
