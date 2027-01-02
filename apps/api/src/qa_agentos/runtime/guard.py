"""Keeps a run alive during a long await, and stops the await when the run no longer needs it.

The engine's cancel signal is not enough: it may never arrive (Hatchet's REST API is optional), and
between graph steps nothing else looks at the run.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Coroutine, Optional, TypeVar

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine
from structlog import get_logger

from qa_agentos.models.domain import Run
from qa_agentos.runtime.events import TERMINAL_STATUSES, RunSupersededError, utc_now

logger = get_logger(__name__)

T = TypeVar("T")

#: How long stopped work may take to clean up, and how long one check may take.
STOP_GRACE_SECONDS = 5.0


class RunStoppedError(RuntimeError):
    """The run ended (usually: was cancelled) while work for it was in progress."""


class RunGuard:
    """Awaits work and, every ``interval`` seconds, writes the heartbeat and checks the run.

    Uses its own connection, so the work and the caller's session are never disturbed. Without an
    engine it only applies the timeout.
    """

    def __init__(self, engine: Optional[AsyncEngine], run_id: uuid.UUID, attempt: int, interval: float) -> None:
        self._engine = engine
        self._run_id = run_id
        self._attempt = attempt
        self._interval = interval

    async def __call__(self, work: Coroutine[Any, Any, T], *, timeout: Optional[float] = None) -> T:
        """Return the result of ``work``.

        Raises :class:`RunStoppedError` if the run ended, :class:`RunSupersededError` if a newer attempt
        owns it, and ``TimeoutError`` after ``timeout`` seconds. The work is cancelled in every case.
        """
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        task = asyncio.ensure_future(work)
        try:
            while True:
                left = None if deadline is None else max(0.0, deadline - loop.time())
                pause = self._interval if self._engine is not None else None
                done, _ = await asyncio.wait({task}, timeout=min((t for t in (left, pause) if t is not None), default=None))
                if done:
                    return task.result()
                if deadline is not None and loop.time() >= deadline:
                    raise TimeoutError(f"stopped after {timeout:g} seconds")
                await self._check()
        finally:
            if not task.done():
                await self._stop(task)

    async def _check(self) -> None:
        try:
            await asyncio.wait_for(self._beat(), STOP_GRACE_SECONDS)
        except (RunStoppedError, RunSupersededError):
            raise
        except Exception as exc:
            # A database hiccup is no reason to abandon the work; the next check tries again.
            logger.warning("Could not check the run", run_id=str(self._run_id), error=type(exc).__name__)

    async def _beat(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            alive = await conn.execute(
                update(Run)
                .where(Run.id == self._run_id, Run.attempt <= self._attempt, Run.status.not_in(TERMINAL_STATUSES))
                .values(heartbeat_at=utc_now())
            )
            if alive.rowcount:
                return
            row = (await conn.execute(select(Run.status, Run.attempt).where(Run.id == self._run_id))).first()
        if row is not None and row.status not in TERMINAL_STATUSES:
            raise RunSupersededError(f"Run {self._run_id} is owned by attempt {row.attempt}; attempt {self._attempt} is stale.")
        raise RunStoppedError(f"Run {self._run_id} ended ({row.status if row else 'deleted'})")

    async def _stop(self, task: "asyncio.Future[Any]") -> None:
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=STOP_GRACE_SECONDS)
        if not done:
            logger.error("Work did not stop after it was cancelled", run_id=str(self._run_id))
        elif not task.cancelled():
            task.exception()  # retrieved, so asyncio does not report it as never handled
