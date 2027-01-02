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
from qa_agentos.runner.target import TargetClient

#: Called with the result of each case as soon as it is known, so a timeout keeps the earlier ones.
Report = Callable[[CaseResult], None]
RunnerEngine = Callable[[ExecutionRequest, TargetClient, Report], Awaitable[None]]

ENABLE_PROBE = "RUNNER_ENABLE_PROBE"


def engines(environment: Mapping[str, str] = os.environ) -> Dict[Engine, RunnerEngine]:
    """The HTTP engine comes with M4. Until then there is only the probe, for testing the platform."""
    if environment.get(ENABLE_PROBE, "").strip().lower() in ("1", "true", "yes", "on"):
        from qa_agentos.runner.probe import run_probe

        return {Engine.HTTP: run_probe}
    return {}


async def run_engine(engine: RunnerEngine, request: ExecutionRequest, client: TargetClient) -> ExecutionResult:
    """Run the engine within the job's time limit and describe what happened."""
    started = datetime.now(timezone.utc)
    cases: List[CaseResult] = []
    status, error = ExecutionStatus.COMPLETED, None
    try:
        async with asyncio.timeout(request.limits.job_timeout_ms / 1000):
            await engine(request, client, cases.append)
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
        error=error,
    )
