"""The runner's HTTP service: checks a job, runs it in its own process and streams the outcome.

A plain ASGI app, because it must notice at once when the worker closes the connection.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Awaitable, Callable, MutableMapping
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set
from uuid import UUID

from pydantic import SecretStr

from qa_agentos.execution_contracts import ContractError, ExecutionRequest
from qa_agentos.execution_contracts.base import MAX_MESSAGE_BYTES
from qa_agentos.runner.engine import ENABLE_PROBE, engines
from qa_agentos.runner.files import open_files
from qa_agentos.runner.isolation import children
from qa_agentos.runner.protocol import (
    EXECUTIONS_PATH,
    FILES_SECONDS,
    HEALTH_PATH,
    MIN_TOKEN_LENGTH,
    PASS_HEADER,
    JobInput,
    Outcome,
    RunnerErrorCode,
    SentFile,
)

Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

KEEPALIVE_SECONDS = 2.0
#: A job ends itself at its time limit. This is how long it may take to report that before it is killed.
REPORT_GRACE_SECONDS = 10.0
_STATUS = {
    RunnerErrorCode.UNAUTHORIZED: 401,
    RunnerErrorCode.REQUEST_INVALID: 422,
    RunnerErrorCode.ENGINE_NOT_AVAILABLE: 501,
    RunnerErrorCode.ALREADY_RUNNING: 409,
    RunnerErrorCode.BUSY: 503,
}


def log(event: str, **fields: Any) -> None:
    """One JSON line. Never log requests, results or passes."""
    print(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), "event": event, **fields}), flush=True)


class _Refused(Exception):
    def __init__(self, code: RunnerErrorCode) -> None:
        super().__init__(code)
        self.code = code


class RunnerService:
    """``owns_children``: every child process belongs to a job, so any other is a leftover to be ended."""

    def __init__(
        self, token: Optional[SecretStr], proxy_url: str, *, max_jobs: int, work_dir: str, owns_children: bool = False
    ) -> None:
        raw = (token.get_secret_value() if token else "").strip()
        if len(raw) < MIN_TOKEN_LENGTH:
            raise ValueError(f"RUNNER_TOKEN must be set and have at least {MIN_TOKEN_LENGTH} characters.")
        self._authorization = f"Bearer {raw}".encode("utf-8")
        self._proxy_url = proxy_url
        self._max_jobs = max_jobs
        self._work_dir = work_dir
        self._engines = engines()
        self._active: Set[UUID] = set()
        self._owns_children = owns_children
        self._processes: Set[int] = set()
        self._process_lock = asyncio.Lock()

    async def __call__(self, scope: MutableMapping[str, Any], receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            raise RuntimeError("only HTTP is supported")
        if (scope["method"], scope["path"]) == ("GET", HEALTH_PATH):
            await _answer(send, 200, {"status": "ok", "jobs": len(self._active)})
        elif (scope["method"], scope["path"]) == ("POST", EXECUTIONS_PATH):
            try:
                await self._execute(dict(scope["headers"]), receive, send)
            except _Refused as exc:
                log("refused", code=exc.code)
                await _answer(send, _STATUS[exc.code], {"code": exc.code})
        else:
            await _answer(send, 404, {"code": "NOT_FOUND"})

    async def _execute(self, headers: Dict[bytes, bytes], receive: Receive, send: Send) -> None:
        if not hmac.compare_digest(headers.get(b"authorization", b""), self._authorization):
            raise _Refused(RunnerErrorCode.UNAUTHORIZED)
        body = await _read_body(receive)
        try:
            request = ExecutionRequest.from_json(body)
            egress_pass = SecretStr(headers[PASS_HEADER.encode("ascii")].decode("ascii"))
        except (ContractError, KeyError, UnicodeDecodeError):
            raise _Refused(RunnerErrorCode.REQUEST_INVALID) from None
        if request.engine not in self._engines:
            raise _Refused(RunnerErrorCode.ENGINE_NOT_AVAILABLE)
        if request.execution_id in self._active:
            raise _Refused(RunnerErrorCode.ALREADY_RUNNING)
        if len(self._active) >= self._max_jobs:
            raise _Refused(RunnerErrorCode.BUSY)

        self._active.add(request.execution_id)
        try:
            job = JobInput(request=SecretStr(body.decode("utf-8")), egress_pass=egress_pass, proxy_url=self._proxy_url)
            await self._stream(request, job, receive, send)
        finally:
            self._active.discard(request.execution_id)

    async def _stream(self, request: ExecutionRequest, job: JobInput, receive: Receive, send: Send) -> None:
        log("started", execution_id=str(request.execution_id))
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/octet-stream")]}
        )
        # Reaches the worker before the job starts: without it, the worker may assume nothing has started.
        await send({"type": "http.response.body", "body": b"\n", "more_body": True})
        folder = tempfile.mkdtemp(prefix="job-", dir=self._work_dir)
        timeout = request.limits.job_timeout_ms / 1000 + REPORT_GRACE_SECONDS
        running = asyncio.ensure_future(self._run_job(job, folder, timeout))
        gone = asyncio.ensure_future(_disconnected(receive))
        try:
            while not (
                await asyncio.wait({running, gone}, timeout=KEEPALIVE_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            )[0]:
                await send({"type": "http.response.body", "body": b"\n", "more_body": True})
            if not running.done():
                log("stopped", execution_id=str(request.execution_id))
                return
            outcome = running.result()
            log("finished", execution_id=str(request.execution_id), error=outcome.error)
            # The worker may be too slow or gone. Then it has the result but not all files.
            async with asyncio.timeout(FILES_SECONDS):
                await _send_outcome(send, outcome, folder)
        except TimeoutError:
            log("files_not_sent", execution_id=str(request.execution_id))
        finally:
            gone.cancel()
            running.cancel()
            await asyncio.gather(running, gone, return_exceptions=True)  # the process is gone after this
            shutil.rmtree(folder, ignore_errors=True)

    async def _run_job(self, job: JobInput, folder: str, timeout: float) -> Outcome:
        """Nothing of the job is running any more when this returns, so nobody can change its files."""
        process: Optional[asyncio.subprocess.Process] = None
        try:
            # Nothing of the service's own environment, which has the token.
            environment = {key: os.environ[key] for key in ("PATH", "PYTHONPATH", ENABLE_PROBE) if key in os.environ}
            async with self._process_lock:
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "qa_agentos.runner.job",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    cwd=folder,
                    env={**environment, "HOME": folder, "TMPDIR": folder, "PYTHONDONTWRITEBYTECODE": "1"},
                    start_new_session=True,
                )  # fmt: skip
                self._processes.add(process.pid)
            async with asyncio.timeout(timeout):
                result = await _talk(process, job.to_json().encode("utf-8"))
                code = await process.wait()
            if code == 0 and result is not None:
                return Outcome(result=result)
            return Outcome(error=RunnerErrorCode.JOB_CRASHED)
        except TimeoutError:
            return Outcome(error=RunnerErrorCode.JOB_TIMED_OUT)
        finally:
            if process is not None:
                await _kill(process)
                self._processes.discard(process.pid)
            if self._owns_children:
                await self._end_leftovers()

    async def _end_leftovers(self) -> None:
        """Ends processes that left their job's process group."""
        async with self._process_lock:  # a job that is just starting is not a leftover
            while leftovers := children() - self._processes:
                for pid in leftovers:
                    try:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)
                    except (ProcessLookupError, ChildProcessError):
                        pass  # asyncio was faster


async def _talk(process: asyncio.subprocess.Process, data: bytes) -> Optional[str]:
    """Send the input and read the result. ``None`` if it is too large or not text."""
    assert process.stdin is not None and process.stdout is not None
    try:
        process.stdin.write(data)
        await process.stdin.drain()
        process.stdin.close()
    except OSError:
        pass  # it died early; the exit code tells
    output = bytearray()
    while chunk := await process.stdout.read(65536):
        output += chunk
        if len(output) > MAX_MESSAGE_BYTES:
            return None
    try:
        return output.decode("utf-8")
    except UnicodeDecodeError:
        return None


async def _send_outcome(send: Send, outcome: Outcome, folder: str) -> None:
    files = list(open_files(folder)) if outcome.result is not None else []
    try:
        sent = tuple(SentFile(name=name, size=size) for name, size, _ in files)
        line = outcome.model_copy(update={"files": sent}).model_dump_json().encode("utf-8") + b"\n"
        await send({"type": "http.response.body", "body": line, "more_body": True})
        for _, size, file in files:
            while size > 0 and (data := file.read(min(size, 65536))):
                size -= len(data)
                await send({"type": "http.response.body", "body": data, "more_body": True})
        await send({"type": "http.response.body", "body": b""})
    finally:
        for _, _, file in files:
            file.close()


async def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill the whole process group, also when the job itself has ended but left something running."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.wait()


async def _read_body(receive: Receive) -> bytes:
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise _Refused(RunnerErrorCode.REQUEST_INVALID)
        body += message.get("body", b"")
        if len(body) > MAX_MESSAGE_BYTES:
            raise _Refused(RunnerErrorCode.REQUEST_INVALID)
        if not message.get("more_body"):
            return bytes(body)


async def _disconnected(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


async def _answer(send: Send, status: int, body: Dict[str, Any]) -> None:
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": json.dumps(body).encode("utf-8")})
