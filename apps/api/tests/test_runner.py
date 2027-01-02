"""The test runner and the worker's client for it: real service and job processes, real egress proxy."""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import tomllib
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Mapping, Optional

import httpx
import pytest
import qa_agentos.runtime.testruns.runner_client as client_module
import yaml
from pydantic import SecretStr
from qa_agentos.core.config import Settings
from qa_agentos.execution_contracts import (
    ArtifactType,
    CaseStatus,
    CredentialKind,
    Engine,
    ExecutionCredential,
    ExecutionLimits,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
    TargetPolicy,
    TestPlan,
)
from qa_agentos.execution_contracts.request import MAX_ARTIFACT_BYTES
from qa_agentos.runner.files import MAX_JOB_BYTES, JobFiles
from qa_agentos.runner.isolation import JOB_MEMORY_BYTES
from qa_agentos.runner.protocol import EXECUTIONS_PATH, PASS_HEADER, Outcome, SentFile
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns import EngineNotStartedError
from qa_agentos.runtime.testruns.runner_client import RunnerClient, RunnerLostError, RunnerNotAvailableError
from qa_agentos.runtime.testruns.verdict import unknown_result
from test_egress_proxy import KEY, OK, Setup, running

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "t" * 20 + "MARKED-runner-token"
PASSWORD = "MARKED-target-password"

#: Replaces the probe inside the job process, to play engines that misbehave.
HOSTILE = '''
import asyncio, json, os, subprocess, sys
import qa_agentos.runner.probe as probe
from qa_agentos.execution_contracts import ArtifactType, AssertionResult, CaseResult, CaseStatus
async def run(request, client, report, files):
    what = request.plan.body["do"]
    note = request.plan.body["note"]
    def tell(value): open(note, "w").write(json.dumps(value))
    if what == "leave_processes":
        code = "import time; time.sleep(600)"
        same = subprocess.Popen([sys.executable, "-c", code])
        away = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        open("secret.txt", "w").write("x")
        tell([os.getpid(), same.pid, away.pid, os.getcwd()])
        if request.plan.body.get("hang"): await asyncio.sleep(600)
    if what == "spy":
        seen = {}
        for path in (f"/proc/{os.getppid()}/environ", f"/proc/{os.getppid()}/mem"):
            try: open(path, "rb").read(1); seen[path] = "readable"
            except OSError as e: seen[path] = type(e).__name__
        tell([dict(os.environ), list(seen.values())])
    if what == "plant_files":
        files.add("good", ArtifactType.TEXT, "text/plain", b"good")
        os.symlink(f"/proc/{os.getppid()}/environ", "artifacts/environ")
        os.symlink("/etc/passwd", "artifacts/passwd")
        os.mkfifo("artifacts/pipe"); os.mkdir("artifacts/folder")
        open("artifacts/big", "wb").truncate(13_000_000)
    if what == "link_folder": os.rmdir("artifacts"); os.symlink("/etc", "artifacts")
    if what == "eat_memory":
        kept = []
        while len(kept) < 100: kept.append(bytearray(b"x") * 10_000_000)
    if what == "print": print("noise"); sys.stdout.flush(); os.write(1, b"noise")
    if what == "crash": raise RuntimeError(request.credentials[0].values["token"].get_secret_value())
    if what == "block":
        import time; tell(os.getpid()); time.sleep(600)
    for case_id in request.plan.case_ids: report(CaseResult(case_id=case_id, status=CaseStatus.PASSED, duration_ms=1, assertions=(AssertionResult(assertion_id='a', passed=True),)))
probe.run_probe = run
'''


class ImpatientClient(RunnerClient):
    """A job that should have been refused or stopped fails its test instead of blocking it."""

    files: Mapping[str, bytes] = {}

    async def execute(self, request: ExecutionRequest) -> ExecutionResult:  # type: ignore[override]
        async with asyncio.timeout(30):
            output = await super().execute(request)
        self.files = output.files
        return output.result


class Runner:
    def __init__(self, url: str, work: Path, log: Path, process: subprocess.Popen[bytes]) -> None:
        self.url, self.work, self.log, self.process = url, work, log, process

    def client(self, **changes: Any) -> RunnerClient:
        values: Dict[str, Any] = {"url": self.url, "token": SecretStr(TOKEN), "pass_key": KEY, **changes}
        return ImpatientClient(**values)

    def shown(self) -> str:
        return self.log.read_text()

    async def idle(self) -> None:
        async with httpx.AsyncClient() as client:
            for _ in range(100):
                if (await client.get(self.url + "/health")).json() == {"status": "ok", "jobs": 0}:
                    return
                await asyncio.sleep(0.05)
        raise AssertionError("the runner is still busy")


@asynccontextmanager
async def runner(tmp_path: Path, proxy: Optional[Setup] = None, *, hostile: bool = False, **settings: str) -> AsyncIterator[Runner]:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    work, log, extra = tmp_path / "work", tmp_path / "runner.log", tmp_path / "extra"
    work.mkdir()
    extra.mkdir()
    if hostile:
        (extra / "sitecustomize.py").write_text(HOSTILE)
    environment = {
        "PATH": os.environ["PATH"], "PYTHONPATH": f"{extra}:{ROOT / 'apps/api/src'}", "RUNNER_TOKEN": TOKEN,
        "RUNNER_PORT": str(port), "RUNNER_WORK_DIR": str(work), "RUNNER_ENABLE_PROBE": "true",
        "EGRESS_PROXY_URL": f"http://127.0.0.1:{proxy.proxy_port if proxy else 9}", **settings,
    }  # fmt: skip
    with log.open("wb") as output:
        process = subprocess.Popen([sys.executable, "-m", "qa_agentos.runner"], env=environment, stdout=output, stderr=output)
    found = Runner(f"http://127.0.0.1:{port}", work, log, process)
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(200):
                try:
                    await client.get(found.url + "/health")
                    break
                except httpx.ConnectError:
                    assert process.poll() is None, found.shown()
                    await asyncio.sleep(0.05)
        yield found
    finally:
        process.kill()
        process.wait()


def case(case_id: str, url: str, method: str = "GET", status: int = 200, **more: Any) -> Dict[str, Any]:
    return {"id": case_id, "method": method, "url": url, "status": status, **more}


def request(body: Dict[str, Any], *ids: str, origin: str = "http://shop.example.com", **changes: Any) -> ExecutionRequest:
    limits = changes.pop("limits", {})
    if "job_timeout_ms" in limits:
        limits = {"case_timeout_ms": limits["job_timeout_ms"], "action_timeout_ms": limits["job_timeout_ms"], **limits}
    values: Dict[str, Any] = {
        "execution_id": uuid.uuid4(), "run_id": uuid.uuid4(), "attempt": 1, "engine": Engine.HTTP, "target_id": uuid.uuid4(),
        "plan": TestPlan(format_version="1.0", case_ids=ids, body=body),
        "target_policy": TargetPolicy(allowed_origins=(origin,), allow_private_network=True),
        "limits": ExecutionLimits(**limits),
        "credentials": () if "target_policy" in changes else (
            ExecutionCredential(
                name="login", kind=CredentialKind.BEARER, origins=(origin,),
                values={"token": SecretStr(PASSWORD)}, expires_at=utc_now() + timedelta(minutes=5),
            ),
        ),
        **changes,
    }  # fmt: skip
    return ExecutionRequest(**values)


def cases(*items: Dict[str, Any], **changes: Any) -> ExecutionRequest:
    return request({"cases": list(items)}, *(item["id"] for item in items), **changes)


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


async def written(path: Path) -> Any:
    for _ in range(200):
        if path.exists() and path.read_text():
            return json.loads(path.read_text())
        await asyncio.sleep(0.05)
    raise AssertionError("the job did not start")


# --------------------------------------------------------------------------- results


async def test_results_come_back_and_the_credential_goes_only_to_the_target(tmp_path):
    async with running() as s, runner(tmp_path, s) as r:
        origin = f"http://shop.example.com:{s.port}"
        job = cases(case("ok", origin + "/a", credential="login"), case("bad", origin + "/b", status=404), origin=origin)
        result = await r.client().execute(job)
        result.check_against(job)
        await r.idle()
        assert [c.status for c in result.cases] == [CaseStatus.PASSED, CaseStatus.FAILED]
        assert result.cases[1].failure.message == "expected 404, got 200: hello"
        assert f"Bearer {PASSWORD}".encode() in s.target.received[0]
        assert "MARKED" not in r.shown() and '"finished"' in r.shown()
        assert list(r.work.iterdir()) == []


@pytest.mark.parametrize("url,method,category,text", [
    ("http://other.example.com/", "GET", FailureCategory.POLICY_BLOCK, "address is not allowed"),
    ("{origin}/", "DELETE", FailureCategory.POLICY_BLOCK, "method DELETE is not allowed"),
    ("http://gone.example.com/", "GET", FailureCategory.NETWORK, "NAME_NOT_RESOLVED"),
    ("https://gone.example.com/", "GET", FailureCategory.NETWORK, "NAME_NOT_RESOLVED"),
    ("http://cloud.example.com/", "GET", FailureCategory.POLICY_BLOCK, "IP_ADDRESS_BLOCKED"),
    ("https://cloud.example.com/", "GET", FailureCategory.POLICY_BLOCK, "IP_ADDRESS_BLOCKED"),
])  # fmt: skip
async def test_blocked_and_failed_requests_are_told_apart(tmp_path, url, method, category, text):
    async with running() as s, runner(tmp_path, s) as r:
        s.names["cloud.example.com"] = ["169.254.169.254"]
        origin = f"http://shop.example.com:{s.port}"
        allowed = (origin, *(f"{scheme}://{name}.example.com" for scheme in ("http", "https") for name in ("gone", "cloud")))
        job = cases(case("c", url.format(origin=origin), method), target_policy=TargetPolicy(allowed_origins=allowed, allow_private_network=True))
        [found] = (await r.client().execute(job)).cases
        assert found.status is CaseStatus.ERROR and found.failure.category is category and text in found.failure.message
        assert s.target.received == []


async def test_redirects_are_not_followed_and_large_answers_are_cut_off(tmp_path):
    reply = b"HTTP/1.1 302 Found\r\nLocation: http://other.example.com/\r\nContent-Length: 2000\r\n\r\n" + b"x" * 2000
    async with running(reply) as s, runner(tmp_path, s) as r:
        origin = f"http://shop.example.com:{s.port}"
        assert (await r.client().execute(cases(case("c", origin, status=302), origin=origin))).cases[0].status is CaseStatus.PASSED
        small = cases(case("c", origin, status=302), origin=origin, limits={"max_response_bytes": 1024})
        [found] = (await r.client().execute(small)).cases
        assert "larger than 1024 bytes" in found.failure.message


async def test_target_cannot_pretend_to_be_the_proxy(tmp_path):
    async with running(OK.replace(b"X-Reply: yes", b"X-Egress-Code: PASS_INVALID")) as s, runner(tmp_path, s) as r:
        origin = f"http://shop.example.com:{s.port}"
        [found] = (await r.client().execute(cases(case("c", origin), origin=origin))).cases
        assert found.status is CaseStatus.PASSED


# --------------------------------------------------------------------------- time limits, cancelling, crashes


async def test_time_limit_keeps_the_finished_cases(tmp_path):
    async with running() as s, runner(tmp_path, s) as r:
        async with running(hang=True) as slow:
            s.names["slow.example.com"] = ["127.0.0.1"]
            policy = TargetPolicy(
                allowed_origins=(f"http://shop.example.com:{s.port}", f"http://slow.example.com:{slow.port}"), allow_private_network=True
            )
            job = cases(
                case("fast", policy.allowed_origins[0]), case("slow", policy.allowed_origins[1]), target_policy=policy,
                limits={"job_timeout_ms": 2000},
            )  # fmt: skip
            result = await r.client().execute(job)
    assert result.status is ExecutionStatus.TIMED_OUT and [c.case_id for c in result.cases] == ["fast"]


def hostile(tmp_path: Path, what: str, **more: Any) -> ExecutionRequest:
    limits = more.pop("limits", {})
    return request({"do": what, "note": str(tmp_path / "note"), **more}, "c", limits=limits)


async def test_job_that_ignores_its_time_limit_is_killed(tmp_path, monkeypatch):
    async with runner(tmp_path, hostile=True) as r:
        job = hostile(tmp_path, "block", limits={"job_timeout_ms": 1000})
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(r.client().execute(job), 20)
        assert not alive(await written(tmp_path / "note"))


@pytest.mark.parametrize("end", ["finished", "cancelled", "runner_killed"])
async def test_nothing_is_left_of_a_job(tmp_path, end):
    async with runner(tmp_path, hostile=True) as r:
        work = asyncio.create_task(r.client().execute(hostile(tmp_path, "leave_processes", hang=end != "finished")))
        if end == "finished":
            assert (await work).status is ExecutionStatus.COMPLETED
        *pids, folder = await written(tmp_path / "note")
        if end == "cancelled":
            assert all(alive(pid) for pid in pids) and Path(folder, "secret.txt").exists()
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
        if end == "runner_killed":
            r.process.kill()
            with pytest.raises(RunnerLostError):
                await work
            await asyncio.sleep(0.2)
            # Its children end with the container; outside of one only the job itself is tied to the service.
            assert not alive(pids[0])
            for pid in pids[1:]:
                os.kill(pid, 9)
            return
        await r.idle()
        assert not [pid for pid in pids if alive(pid)]
        assert list(r.work.iterdir()) == []


async def test_crashed_job_shows_only_the_type_of_its_error(tmp_path):
    async with runner(tmp_path, hostile=True) as r:
        with pytest.raises(RunnerLostError, match="JOB_CRASHED"):
            await r.client().execute(hostile(tmp_path, "crash"))
        assert "RuntimeError" in r.shown() and "MARKED" not in r.shown()
        assert (await r.client().execute(hostile(tmp_path, "print"))).status is ExecutionStatus.COMPLETED


async def test_job_has_its_own_memory_limit(tmp_path):
    async with runner(tmp_path, hostile=True) as r:
        with pytest.raises(RunnerLostError, match="JOB_CRASHED"):
            await r.client().execute(hostile(tmp_path, "eat_memory"))
        assert "job failed: MemoryError" in r.shown()


async def test_largest_allowed_response_fits_into_a_job(tmp_path):
    size = MAX_ARTIFACT_BYTES
    async with running(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % size + b"x" * size) as s, runner(tmp_path, s) as r:
        origin = f"http://shop.example.com:{s.port}"
        job = cases(case("c", origin), origin=origin, limits={"max_response_bytes": size})
        assert (await r.client().execute(job)).cases[0].status is CaseStatus.PASSED


def test_all_jobs_together_fit_into_the_container():
    found = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())["services"]["http-runner"]
    assert (found["environment"]["RUNNER_MAX_JOBS"], found["mem_limit"]) == ("${RUNNER_MAX_JOBS:-4}", "1g")
    assert ":size=64m," in found["tmpfs"][0] and 4 * MAX_JOB_BYTES <= 50 * 1024**2
    assert 4 * JOB_MEMORY_BYTES + 64 * 1024**2 <= 0.85 * 1024**3


async def test_job_cannot_read_the_runner_token(tmp_path):
    async with runner(tmp_path, hostile=True) as r:
        await r.client().execute(hostile(tmp_path, "spy"))
        environment, parent = await written(tmp_path / "note")
        assert "RUNNER_TOKEN" not in environment and "MARKED" not in str(environment)
        assert parent == ["PermissionError", "PermissionError"]


# --------------------------------------------------------------------------- refused before the start


async def test_busy_runner_makes_the_worker_wait_and_then_give_up(tmp_path, monkeypatch):
    monkeypatch.setattr(client_module, "BUSY_WAIT_SECONDS", 1.5)
    async with runner(tmp_path, hostile=True, RUNNER_MAX_JOBS="1") as r:
        first = asyncio.create_task(r.client().execute(hostile(tmp_path, "leave_processes", hang=True)))
        await written(tmp_path / "note")
        with pytest.raises(RunnerNotAvailableError, match="no free place"):
            await r.client().execute(hostile(tmp_path, "nothing"))
        monkeypatch.setattr(client_module, "BUSY_WAIT_SECONDS", 15)
        second = asyncio.create_task(r.client().execute(hostile(tmp_path, "nothing")))
        await asyncio.sleep(0.5)
        first.cancel()
        assert (await second).status is ExecutionStatus.COMPLETED


async def test_same_execution_never_runs_twice_at_once(tmp_path):
    async with runner(tmp_path, hostile=True) as r:
        job = hostile(tmp_path, "leave_processes", hang=True)
        first = asyncio.create_task(r.client().execute(job))
        await written(tmp_path / "note")
        with pytest.raises(RunnerLostError, match="ALREADY_RUNNING"):  # so not "certainly not started"
            await r.client().execute(job)
        assert not first.done()
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await r.idle()


@pytest.mark.parametrize("changes,message", [
    ({"token": SecretStr("wrong" * 10)}, "UNAUTHORIZED"),
    ({"token": None}, "RUNNER_TOKEN"),
    ({"pass_key": None}, "EGRESS_PROXY_KEY"),
    ({"url": "http://127.0.0.1:9"}, "cannot be reached"),
])  # fmt: skip
async def test_refused_jobs_have_certainly_not_started(tmp_path, changes, message):
    async with runner(tmp_path, hostile=True) as r:
        with pytest.raises(EngineNotStartedError, match=message) as error:
            await r.client(**changes).execute(hostile(tmp_path, "block"))
        assert "MARKED" not in str(error.value) and not (tmp_path / "note").exists()


async def test_service_refuses_bad_requests(tmp_path):
    async with runner(tmp_path) as r, httpx.AsyncClient(base_url=r.url) as client:
        good = {"Authorization": f"Bearer {TOKEN}", PASS_HEADER: "x"}
        body = cases(case("c", "http://shop.example.com")).to_json()
        for headers, content, status in (
            (good, "{}", 422),
            (good, body.replace('"http"', '"browser"', 1), 501 if '"engine":"http"' in body else 422),
            ({"Authorization": good["Authorization"]}, body, 422),
            ({PASS_HEADER: "x"}, body, 401),
            (good, b"x" * (8 * 1024 * 1024 + 1), 422),
        ):
            assert (await client.post(EXECUTIONS_PATH, headers=headers, content=content)).status_code == status
        assert (await client.get("/docs")).status_code == 404


@pytest.mark.parametrize("token", ["", "short"])
def test_service_does_not_start_without_a_good_token(token):
    done = subprocess.run(
        [sys.executable, "-m", "qa_agentos.runner"], env={"PYTHONPATH": str(ROOT / "apps/api/src"), "RUNNER_TOKEN": token},
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert done.returncode == 1 and "RUNNER_TOKEN must be set" in done.stderr


async def test_probe_is_off_by_default(tmp_path):
    async with runner(tmp_path, RUNNER_ENABLE_PROBE="") as r:
        with pytest.raises(RunnerNotAvailableError, match="ENGINE_NOT_AVAILABLE"):
            await r.client().execute(cases(case("c", "http://shop.example.com"), engine=Engine.BROWSER))


@pytest.mark.parametrize("answer", [b"", b"\n\n", b'\n{"result": "{}"', b'{"result": null, "error": null}\n', b"[]\n"])
async def test_incomplete_answer_counts_as_lost(answer):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=answer))
    with pytest.raises(RunnerLostError) as error:
        await RunnerClient("http://runner", SecretStr(TOKEN), KEY, transport=transport).execute(cases(case("c", "http://shop.example.com")))
    assert not isinstance(error.value, EngineNotStartedError)


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.ReadTimeout, httpx.WriteError, httpx.RemoteProtocolError])
async def test_lost_connection_is_not_reported_as_not_started(error):
    def fail(sent: httpx.Request) -> httpx.Response:
        raise error(f"cannot send {sent.headers} {PASSWORD}")

    with pytest.raises(RunnerLostError) as raised:
        await RunnerClient("http://runner", SecretStr(TOKEN), KEY, transport=httpx.MockTransport(fail)).execute(
            cases(case("c", "http://shop.example.com"))
        )
    assert "MARKED" not in str(raised.value)


# --------------------------------------------------------------------------- files


async def test_files_come_back_with_the_result(tmp_path):
    body = bytes(range(256)) * 4000 + b"\n\n"
    async with running(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: %d\r\n\r\n" % len(body) + body) as s:
        async with runner(tmp_path, s) as r:
            origin = f"http://shop.example.com:{s.port}"
            client = r.client()
            job = cases(case("a", origin, save="screenshot"), case("b", origin), case("c", origin, save="text"), origin=origin)
            result = await client.execute(job)
            result.check_against(job)
            assert [(a.name, a.case_id, a.size_bytes) for a in result.artifacts] == [("response-1", "a", len(body)), ("response-3", "c", len(body))]
            assert client.files == {"response-1": body, "response-3": body}
            await r.idle()
            assert list(r.work.iterdir()) == []


async def test_planted_links_and_oversized_files_are_not_sent(tmp_path):
    async with runner(tmp_path, hostile=True) as r:
        client = r.client()
        assert (await client.execute(hostile(tmp_path, "plant_files"))).status is ExecutionStatus.COMPLETED
        assert client.files == {"good": b"good"}
        assert (await client.execute(hostile(tmp_path, "link_folder"))).status is ExecutionStatus.COMPLETED
        assert client.files == {}


def test_engine_files_stay_within_the_limits(tmp_path):
    files = JobFiles(tmp_path, ExecutionLimits(max_artifact_bytes=10, max_total_artifact_bytes=15))
    assert files.add("a", ArtifactType.TEXT, "text/plain", b"x" * 10)
    assert not files.add("b", ArtifactType.TEXT, "text/plain", b"x" * 6)
    assert files.add("c", ArtifactType.TEXT, "text/plain", b"x" * 5)
    assert not files.add("d", ArtifactType.TEXT, "text/plain", b"x")
    assert [a.name for a in files.references] == ["a", "c"]
    with pytest.raises(ValueError):
        files.add("../x", ArtifactType.TEXT, "text/plain", b"")
    with pytest.raises(ValueError, match="unique"):
        files.add("a", ArtifactType.TEXT, "text/plain", b"")


@pytest.mark.parametrize("sizes,sent,expected", [
    ((3, 4), b"abcdefg", {"f0": b"abc", "f1": b"defg"}),
    ((3, 4), b"abcde", {"f0": b"abc"}),
    ((0, 2), b"", {"f0": b""}),
    ((60, 41), b"x" * 101, {}),  # more than the worker accepts
])  # fmt: skip
async def test_lost_files_do_not_lose_the_result(monkeypatch, sizes, sent, expected):
    monkeypatch.setattr(client_module, "MAX_FILES_BYTES", 100)
    job = cases(case("c", "http://shop.example.com"))
    result = unknown_result(job, ExecutionStatus.FAILED, "X", "x", utc_now(), utc_now())
    line = Outcome(result=result.to_json(), files=tuple(SentFile(name=f"f{i}", size=size) for i, size in enumerate(sizes)))

    async def stream() -> AsyncIterator[bytes]:
        data = b"\n\n" + line.model_dump_json().encode() + b"\n" + sent
        for start in range(0, len(data), 7):
            yield data[start : start + 7]
        if sent and len(sent) < sum(sizes):
            raise httpx.ReadError("gone")

    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=stream()))
    output = await RunnerClient("http://runner", SecretStr(TOKEN), KEY, transport=transport).execute(job)
    assert output.result == result and output.files == expected


# --------------------------------------------------------------------------- deployment


def test_client_uses_the_settings():
    settings = Settings(RUNNER_URL="http://r:1/", RUNNER_TOKEN=SecretStr(TOKEN), EGRESS_PROXY_KEY=KEY)
    client = RunnerClient.from_settings(settings)
    assert client._url == "http://r:1" + EXECUTIONS_PATH and TOKEN not in repr(settings)


def test_image_has_the_locked_versions_and_needs_nothing_else():
    lock = {p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    lines = (ROOT / "deploy/runner/requirements.txt").read_text().splitlines()
    pins = dict(line.split("==") for line in lines if line and not line.startswith("#"))
    assert pins == {name: lock[name] for name in pins}
    script = (
        # Optional extras that are installed here but not in the image.
        "import sys; sys.modules.update(dict.fromkeys(('zstandard', 'pygments', 'rich', 'watchfiles', 'brotli', 'brotlicffi', 'dotenv')));"
        "import qa_agentos.runner.__main__, qa_agentos.runner.job, qa_agentos.runner.probe;"
        "print(*{m for m in sys.modules if m.startswith('qa_agentos.')}, *{m.partition('.')[0] for m, loaded in sys.modules.items() if loaded} - sys.stdlib_module_names)"
    )
    loaded = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, env={"PYTHONPATH": str(ROOT / "apps/api/src")})
    names = [name for name in loaded.stdout.split() if not name.startswith("_")]
    own = {name.split(".")[1] for name in names if name.startswith("qa_agentos.")}
    assert own == {"runner", "execution_contracts"}
    assert {name for name in names if "." not in name} <= {"qa_agentos", *(name.replace("-", "_") for name in pins)}


def test_compose_gives_the_runner_nothing_it_does_not_need():
    services = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())["services"]
    found = services["http-runner"]
    assert found["networks"] == ["runners"] and "ports" not in found and "volumes" not in found
    assert found["read_only"] and found["cap_drop"] == ["ALL"] and found["security_opt"] == ["no-new-privileges:true"]
    assert found["mem_limit"] and found["cpus"] and found["pids_limit"] and "init" not in found
    assert set(found["environment"]) == {"RUNNER_TOKEN", "RUNNER_MAX_JOBS", "RUNNER_ENABLE_PROBE", "EGRESS_PROXY_URL"}
    assert set(services["worker"]["networks"]) == {"default", "runners"}
    for name, service in services.items():
        keys: List[str] = [re.sub(r"[:=].*", "", key) for key in service.get("environment") or {}]
        assert ("RUNNER_TOKEN" in keys) == (name in ("http-runner", "worker")), name
