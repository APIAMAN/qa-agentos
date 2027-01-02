from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Response
from qa_agentos.core.database import get_db
from qa_agentos.core.errors import NotFoundError
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.auth.service import require_scope
from qa_agentos.modules.runs.service import RunsService, resolve_project_id
from qa_agentos.modules.test_results.junit import junit_xml
from qa_agentos.modules.test_results.schemas import CaseResultStatus, TestResultsResponse
from qa_agentos.modules.test_results.service import load_cases, load_executions, load_notes
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/runs", tags=["Test results"])


@router.get("/{run_id}/test-results", response_model=TestResultsResponse)
async def get_test_results(
    run_id: uuid.UUID,
    status: Optional[CaseResultStatus] = Query(None, description="Only cases with this status"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("runs:read")),
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
) -> TestResultsResponse:
    """Every test execution of the run, and the cases of the latest one."""
    project_id = await resolve_project_id(db, identity, x_project_id)
    run = await RunsService.get_run(db, run_id, project_id)
    executions = await load_executions(db, run)
    items, total = (
        await load_cases(db, executions[-1].id, status=status, limit=limit, offset=offset) if executions else ([], 0)
    )
    notes = await load_notes(db, run.id)
    return TestResultsResponse(
        run_id=run.id, executions=executions, notes=notes, items=items, total=total, limit=limit, offset=offset
    )


@router.get("/{run_id}/test-results/junit", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
async def get_junit_xml(
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    identity: Identity = Depends(require_scope("runs:read")),
    x_project_id: Optional[uuid.UUID] = Header(None, alias="X-Project-Id"),
) -> Response:
    """The latest execution's cases as JUnit XML."""
    run = await RunsService.get_run(db, run_id, await resolve_project_id(db, identity, x_project_id))
    executions = await load_executions(db, run)
    if not executions:
        raise NotFoundError(message="This run has not started any tests")
    cases, _ = await load_cases(db, executions[-1].id)
    return Response(
        junit_xml(executions[-1], cases),
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="junit-{run_id}.xml"', "X-Content-Type-Options": "nosniff"},
    )
