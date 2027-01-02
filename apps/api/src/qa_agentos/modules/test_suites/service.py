"""Saved test plans. A plan is taken from a run that has already checked and started it."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any, Dict, List, Optional, Tuple

from qa_agentos.core.agent_kinds import API_TEST, SUITE_INPUT
from qa_agentos.core.errors import APIError, ConflictError, NotFoundError
from qa_agentos.execution_contracts import Engine
from qa_agentos.execution_contracts.base import canonical_json
from qa_agentos.models.domain import AgentDefinition, AgentVersion, Run, TestSuite
from qa_agentos.modules.api_tests.engine import describe_case
from qa_agentos.modules.auth.schemas import Identity
from qa_agentos.modules.runs.dispatcher import RunDispatcher
from qa_agentos.modules.runs.schemas import RunCreateRequest
from qa_agentos.modules.runs.service import RunsService
from qa_agentos.modules.targets.store import TARGET_INPUT
from qa_agentos.modules.test_suites.schemas import SuiteCase, SuiteRunCreate, TestSuiteCreate
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns.records import find_execution, recorded_request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

logger = get_logger(__name__)


class TestSuitesService:
    __test__ = False  # not a pytest class

    @staticmethod
    async def create(db: AsyncSession, identity: Identity, project_id: uuid.UUID, payload: TestSuiteCreate) -> TestSuite:
        run = await RunsService.get_run(db, payload.run_id, project_id)
        step = await find_execution(db, run.id)
        if step is None:
            raise ConflictError(message="This run has not started any tests, so there is nothing to save")
        request = recorded_request(step)
        if request.engine is not Engine.HTTP:
            raise ConflictError(message="Only API tests can be saved as a suite")
        plan = request.plan.model_dump(mode="json")
        latest = (
            await db.execute(
                select(func.max(TestSuite.version)).where(TestSuite.project_id == project_id, TestSuite.name == payload.name)
            )
        ).scalar_one()
        suite = TestSuite(
            id=uuid.uuid4(),
            project_id=project_id,
            name=payload.name,
            version=(latest or 0) + 1,
            engine=request.engine.value,
            plan=plan,
            plan_hash=hashlib.sha256(canonical_json(plan).encode("ascii")).hexdigest(),
            case_count=len(request.plan.case_ids),
            target_id=request.target_id,
            source_run_id=run.id,
            created_by=identity.user_id,
            created_at=utc_now(),
        )
        db.add(suite)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise ConflictError(message=f"Another version of '{payload.name}' was saved at the same time. Try again.") from None
        logger.info("Saved test suite", suite_id=str(suite.id), version=suite.version, cases=suite.case_count)
        return suite

    @staticmethod
    async def get(db: AsyncSession, project_id: uuid.UUID, suite_id: uuid.UUID) -> TestSuite:
        suite = (
            await db.execute(select(TestSuite).where(TestSuite.id == suite_id, TestSuite.project_id == project_id))
        ).scalar_one_or_none()
        if suite is None:
            raise NotFoundError(message=f"Test suite {suite_id} not found in current project")
        return suite

    @staticmethod
    async def cases(db: AsyncSession, suite_id: uuid.UUID) -> List[SuiteCase]:
        """The caller has checked access to the suite."""
        document = (await db.execute(select(TestSuite.plan).where(TestSuite.id == suite_id))).scalar_one()
        body: Any = document["body"]
        return [SuiteCase(case_id=case["id"], description=describe_case(case)) for case in body["cases"]]

    @staticmethod
    async def list(
        db: AsyncSession, project_id: uuid.UUID, name: Optional[str], latest_only: bool, limit: int, offset: int
    ) -> Tuple[List[TestSuite], int]:
        conditions = [TestSuite.project_id == project_id]
        if name is not None:
            conditions.append(TestSuite.name == name)
        source = select(TestSuite)
        if latest_only:
            newest = select(TestSuite.name, func.max(TestSuite.version).label("version")).where(*conditions).group_by(TestSuite.name).subquery()
            source = source.join(newest, (TestSuite.name == newest.c.name) & (TestSuite.version == newest.c.version))
        source = source.where(*conditions)
        total = (await db.execute(select(func.count()).select_from(source.subquery()))).scalar_one()
        rows = await db.execute(source.order_by(TestSuite.name, TestSuite.version.desc()).offset(offset).limit(limit))
        return [*rows.scalars().all()], total

    @staticmethod
    async def start(
        db: AsyncSession,
        identity: Identity,
        suite: TestSuite,
        payload: SuiteRunCreate,
        idempotency_key: Optional[str],
        dispatcher: RunDispatcher,
    ) -> Tuple[Run, bool]:
        """Run the suite with the newest API test agent. No model is involved."""
        slug = (
            await db.execute(
                select(AgentDefinition.slug)
                .join(AgentVersion, AgentVersion.agent_id == AgentDefinition.id)
                .where(AgentDefinition.agent_type == API_TEST, AgentVersion.status == "active")
                .order_by(AgentDefinition.slug)
                .limit(1)
            )
        ).scalar_one_or_none()
        if slug is None:
            raise APIError(status_code=409, code="AGENT_VERSION_NOT_ACTIVE", message="There is no active API test agent")
        values: Dict[str, Any] = {
            TARGET_INPUT: str(payload.target_id or suite.target_id),
            SUITE_INPUT: str(suite.id),
            **{field: value for field in ("base_url", "credentials", "token_url") if (value := getattr(payload, field))},
        }
        return await RunsService.create_run(
            db, identity, RunCreateRequest(agent=slug, input=values), idempotency_key, dispatcher, suite.project_id
        )
