"""Sends an execution to the test runner and waits for its result.

Engines call this from ``execute``. Cancelling the call closes the connection, which stops the job.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Dict, Optional, Tuple

import httpx
from pydantic import SecretStr, ValidationError
from structlog import get_logger

from qa_agentos.core.config import Settings
from qa_agentos.egress.passes import EgressPassError, PassSigner
from qa_agentos.execution_contracts import ExecutionRequest, ExecutionResult
from qa_agentos.execution_contracts.base import MAX_MESSAGE_BYTES
from qa_agentos.runner.protocol import EXECUTIONS_PATH, FILES_SECONDS, PASS_HEADER, Outcome, RunnerErrorCode
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns.engine import EngineNotStartedError, ExecutionOutput

logger = get_logger(__name__)

#: How long to wait for a free place. Together with the runner's own grace period it stays below
#: ``JOB_TIMEOUT_GRACE_SECONDS``, so waiting never costs a job its time.
BUSY_WAIT_SECONDS = 15.0
_BUSY_PAUSE = 1.0
#: The runner sends an empty line every 2 seconds, so a longer silence means that it is gone.
_SILENCE_SECONDS = 15.0
#: They are kept in memory. The browser engine (M5) will need more and then a file on disk.
MAX_FILES_BYTES = 32 * 1024 * 1024
_PASS_EXTRA = timedelta(seconds=60)


class RunnerNotAvailableError(EngineNotStartedError):
    """The runner did not take the job."""


class RunnerLostError(Exception):
    """The runner took the job, but there is no result."""


class RunnerClient:
    def __init__(
        self,
        url: str,
        token: Optional[SecretStr],
        pass_key: Optional[SecretStr],
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self._url = url.rstrip("/") + EXECUTIONS_PATH
        self._token = token
        self._pass_key = pass_key
        self._transport = transport

    @classmethod
    def from_settings(cls, settings: Settings) -> "RunnerClient":
        return cls(settings.RUNNER_URL, settings.RUNNER_TOKEN, settings.EGRESS_PROXY_KEY)

    async def execute(self, request: ExecutionRequest) -> ExecutionOutput:
        """Raises :class:`RunnerNotAvailableError` only if the tests have certainly not started."""
        try:
            signer = PassSigner(self._pass_key)
        except EgressPassError as exc:
            raise RunnerNotAvailableError(str(exc)) from None
        token = self._token.get_secret_value().strip() if self._token else ""
        if not token:
            raise RunnerNotAvailableError("RUNNER_TOKEN is not set.")
        lifetime = timedelta(milliseconds=request.limits.job_timeout_ms) + _PASS_EXTRA
        egress_pass = signer.issue(request.execution_id, request.target_policy, utc_now() + lifetime)
        headers = {
            "Authorization": f"Bearer {token}",
            PASS_HEADER: egress_pass.get_secret_value(),
            "Content-Type": "application/json",
        }
        timeout = httpx.Timeout(_SILENCE_SECONDS, connect=5.0)
        give_up = asyncio.get_running_loop().time() + BUSY_WAIT_SECONDS
        async with httpx.AsyncClient(timeout=timeout, trust_env=False, transport=self._transport) as client:
            while (answer := await self._send(client, headers, request)) is None:
                if asyncio.get_running_loop().time() >= give_up:
                    raise RunnerNotAvailableError("The test runner has no free place.")
                await asyncio.sleep(_BUSY_PAUSE)
        outcome, files = answer
        if outcome.error is RunnerErrorCode.JOB_TIMED_OUT:
            raise TimeoutError("the runner stopped the job at its time limit")
        if outcome.result is None:
            raise RunnerLostError(f"The job ended without a result ({outcome.error}).")
        return ExecutionOutput(ExecutionResult.from_json(outcome.result), files)

    async def _send(
        self, client: httpx.AsyncClient, headers: dict[str, str], request: ExecutionRequest
    ) -> Optional[Tuple[Outcome, Dict[str, bytes]]]:
        """The outcome and files, or ``None`` if the runner is busy."""
        # httpx errors can contain the request, which has credentials: keep only their type.
        try:
            async with client.stream("POST", self._url, headers=headers, content=request.to_json()) as response:
                if response.status_code != 200:
                    code = await _refusal(response)
                    if code is RunnerErrorCode.BUSY:
                        return None
                    if code is None or code is RunnerErrorCode.ALREADY_RUNNING:
                        raise RunnerLostError(
                            f"Unexpected answer from the test runner ({code or response.status_code})."
                        )
                    raise RunnerNotAvailableError(f"The test runner refused the job ({code}).")
                return await _receive(response)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise RunnerNotAvailableError(f"The test runner cannot be reached ({type(exc).__name__}).") from None
        except httpx.HTTPError as exc:
            raise RunnerLostError(f"Lost the connection to the test runner ({type(exc).__name__}).") from None


async def _refusal(response: httpx.Response) -> Optional[RunnerErrorCode]:
    body = await response.aread()
    for code in (
        RunnerErrorCode.UNAUTHORIZED, RunnerErrorCode.REQUEST_INVALID, RunnerErrorCode.ENGINE_NOT_AVAILABLE,
        RunnerErrorCode.ALREADY_RUNNING, RunnerErrorCode.BUSY,
    ):  # fmt: skip
        if f'"{code}"'.encode() in body[:200]:
            return code
    return None


async def _receive(response: httpx.Response) -> Tuple[Outcome, Dict[str, bytes]]:
    """The outcome and the complete files. Once the outcome is known, lost files no longer matter to it."""
    # The result is JSON inside JSON, so quotes and line breaks are escaped and it can grow.
    limit = 2 * MAX_MESSAGE_BYTES
    chunks = response.aiter_bytes()
    line, rest = bytearray(), b""
    async for chunk in chunks:
        if not line:
            chunk = chunk.lstrip(b"\n")
        head, end, rest = chunk.partition(b"\n")
        line += head
        if len(line) > limit:
            raise RunnerLostError("The runner's answer is too large.")
        if end:
            break
    try:
        outcome = Outcome.model_validate_json(bytes(line))
    except ValidationError:
        raise RunnerLostError("The runner's answer is not complete.") from None

    files: Dict[str, bytes] = {}
    if sum(file.size for file in outcome.files) > MAX_FILES_BYTES:
        logger.warning("The runner announced too many files", files=len(outcome.files))
        return outcome, files
    buffer = bytearray(rest)
    try:
        async with asyncio.timeout(FILES_SECONDS):
            for file in outcome.files:
                while len(buffer) < file.size:
                    buffer += await anext(chunks)
                files[file.name] = bytes(buffer[: file.size])
                del buffer[: file.size]
    except (httpx.HTTPError, TimeoutError, StopAsyncIteration) as exc:
        logger.warning("Not all files arrived from the test runner", error=type(exc).__name__)
    return outcome, files
