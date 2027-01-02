"""What an engine inside the runner looks like, and which ones exist."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Mapping

from qa_agentos.execution_contracts import (
    CaseResult,
    Engine,
    ExecutionError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
)
from qa_agentos.runner.files import JobFiles
from qa_agentos.runner.target import TargetClient

#: Called with the result of each case as soon as it is known, so a timeout keeps the earlier ones.
Report = Callable[[CaseResult], None]
RunnerEngine = Callable[[ExecutionRequest, TargetClient, Report, JobFiles], Awaitable[None]]

ENABLE_PROBE = "RUNNER_ENABLE_PROBE"


def engines(environment: Mapping[str, str] = os.environ) -> Dict[Engine, RunnerEngine]:
    """The browser engine comes with M5. The probe replaces the HTTP engine, for testing the platform."""
    if environment.get(ENABLE_PROBE, "").strip().lower() in ("1", "true", "yes", "on"):
        from qa_agentos.runner.probe import run_probe

        return {Engine.HTTP: run_probe}
    from qa_agentos.runner.http_engine import run_http

    return {Engine.HTTP: run_http}


async def run_engine(
    engine: RunnerEngine, request: ExecutionRequest, client: TargetClient, files: JobFiles
) -> ExecutionResult:
    """Run the engine within the job's time limit and describe what happened."""
    started = datetime.now(timezone.utc)
    cases: List[CaseResult] = []
    status, error = ExecutionStatus.COMPLETED, None
    try:
        async with asyncio.timeout(request.limits.job_timeout_ms / 1000):
            await engine(request, client, cases.append, files)
    except TimeoutError:
        status = ExecutionStatus.TIMED_OUT
        error = ExecutionError(code="JOB_TIMED_OUT", message="The tests did not finish in time.")
    return ExecutionResult(
        execution_id=request.execution_id,
        attempt=request.attempt,
        engine=request.engine,
        status=status,
        started_at=started,
        finished_at=datetime.now(timezone.utc),
        cases=tuple(cases),
        artifacts=tuple(files.references),
        error=error,
    )
