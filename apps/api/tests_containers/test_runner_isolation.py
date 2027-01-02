"""The test runner as deployed: real image, real Compose networks, with the worker's own client.

Needs Docker, see ``test_egress_isolation.py``. The client runs here and not in a container, so a small
relay connects it to the runner, which has no published port.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List

import pytest
from pydantic import SecretStr
from qa_agentos.execution_contracts import (
    CaseStatus,
    CredentialKind,
    Engine,
    ExecutionCredential,
    ExecutionRequest,
    ExecutionStatus,
    TargetPolicy,
    TestPlan,
)
from qa_agentos.runtime.testruns.runner_client import RunnerClient, RunnerLostError
from test_egress_isolation import FETCH, ROOT, SERVER, address, docker

PROJECT = f"qa-runner-{uuid.uuid4().hex[:8]}"
KEY, TOKEN = uuid.uuid4().hex * 2, uuid.uuid4().hex * 2
PASSWORD = f"MARKED-{uuid.uuid4().hex}"
RUNNER = f"{PROJECT}-http-runner-1"
SHOP, RELAY, INTERNAL = f"{PROJECT}-shop", f"{PROJECT}-relay", f"{PROJECT}-internal"
RELAY_CODE = """
import asyncio
async def pipe(reader, writer):
    try:
        while data := await reader.read(65536): writer.write(data); await writer.drain()
    except OSError: pass
    writer.close()
async def handle(reader, writer):
    try: up_reader, up_writer = await asyncio.open_connection("http-runner", 8100)
    except OSError: return writer.close()
    await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
async def main():
    async with await asyncio.start_server(handle, "", 80) as server: await server.serve_forever()
asyncio.run(main())
"""
#: Loaded by Python at its start. Lets a test ask for a job that misbehaves; others use the real probe.
MISBEHAVE = """
import asyncio, subprocess, sys
import qa_agentos.runner.probe as probe
real = probe.run_probe
async def run(request, client, report, files):
    what = request.plan.body.get("do")
    if what == "eat_memory":
        kept = []
        while True: kept.append(bytearray(b"x") * 10_000_000)
    if what == "hang":
        for own_session in (False, True):
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=own_session)
        open("secret.txt", "w").write("x")
        await asyncio.sleep(600)
    if "base_url" in request.plan.body:  # the probe takes the place of the API test engine
        from qa_agentos.runner.http_engine import run_http
        return await run_http(request, client, report, files)
    await real(request, client, report, files)
probe.run_probe = run
"""
PROCESSES = "import os; print(*[open(f'/proc/{p}/cmdline').read().replace(chr(0), ' ') for p in os.listdir('/proc') if p.isdigit() and int(p) != os.getpid()], sep='\\n')"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunnerClient]:
    folder = tmp_path_factory.mktemp("override")
    folder.chmod(0o755)
    (folder / "sitecustomize.py").write_text(MISBEHAVE)
    override = {"services": {"http-runner": {"environment": {"PYTHONPATH": "/app:/extra"}, "volumes": [f"{folder}:/extra:ro"]}}}
    (folder / "override.json").write_text(json.dumps(override))
    files = ["-f", str(ROOT / "deploy/docker-compose.yml"), "-f", str(folder / "override.json")]
    environment = {**os.environ, "EGRESS_PROXY_KEY": KEY, "RUNNER_TOKEN": TOKEN, "RUNNER_ENABLE_PROBE": "true", "ALLOW_PRIVATE_TARGETS": "true"}

    def compose(*args: str) -> str:
        command = ["docker", "compose", "--env-file", os.devnull, "-p", PROJECT, *files, "--profile", "runners", *args]
        done = subprocess.run(command, capture_output=True, text=True, timeout=300, env=environment)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    try:
        compose("up", "-d", "--build", "--wait", "http-runner")
        name = docker("inspect", "-f", "{{.Config.Image}}", compose("ps", "-q", "http-runner"))
        docker("run", "-d", "--name", SHOP, "--network", f"{PROJECT}_egress", "--network-alias", "shop", "--user", "0", name, "python", "-c", SERVER, "shop")
        docker("network", "create", INTERNAL)
        docker("run", "-d", "--name", INTERNAL, "--network", INTERNAL, "--network-alias", "postgres", "--user", "0", name, "python", "-c", SERVER, "internal")
        docker("run", "-d", "--name", RELAY, "--network", INTERNAL, "-p", "127.0.0.1::80", "--user", "0", name, "python", "-c", RELAY_CODE)
        docker("network", "connect", f"{PROJECT}_runners", RELAY)
        port = docker("port", RELAY, "80").rpartition(":")[2]
        time.sleep(1)
        yield RunnerClient(f"http://127.0.0.1:{port}", SecretStr(TOKEN), SecretStr(KEY))
    finally:
        docker("rm", "-f", SHOP, INTERNAL, RELAY, check=False)
        compose("down", "--rmi", "local")
        docker("network", "rm", INTERNAL, check=False)


def inside(code: str, *args: str) -> str:
    return docker("exec", RUNNER, "python", "-c", code, *args)


def jobs() -> List[str]:
    return [line for line in inside(PROCESSES).splitlines() if line.strip() and "qa_agentos.runner " not in line + " "]


def leftovers() -> Any:
    return jobs(), inside("import os; print(os.listdir('/work'))")


def request(body: Dict[str, Any], *origins: str) -> ExecutionRequest:
    origins = origins or ("http://shop",)
    credential = ExecutionCredential(
        name="login", kind=CredentialKind.BEARER, origins=origins[:1], values={"token": SecretStr(PASSWORD)},
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )  # fmt: skip
    return ExecutionRequest(
        execution_id=uuid.uuid4(), run_id=uuid.uuid4(), attempt=1, engine=Engine.HTTP, target_id=uuid.uuid4(),
        plan=TestPlan(format_version="1.0", case_ids=("c",), body=body), credentials=(credential,),
        target_policy=TargetPolicy(allowed_origins=origins, allow_private_network=True),
    )  # fmt: skip


def get(url: str) -> Dict[str, Any]:
    return {"cases": [{"id": "c", "method": "GET", "url": url, "status": 200, "credential": "login"}]}


async def wait_for_job() -> None:
    for _ in range(60):
        if len(jobs()) >= 3:
            return
        await asyncio.sleep(0.25)
    raise AssertionError("the job did not start")


async def test_job_reaches_its_target_and_nothing_else(client):
    assert (await client.execute(request(get("http://shop/")))).result.cases[0].status is CaseStatus.PASSED
    for url in ("http://postgres", "http://host.docker.internal"):
        assert (await client.execute(request(get(url + "/"), url))).result.cases[0].status is CaseStatus.ERROR
    for url in ("http://shop/", f"http://{address(SHOP)}/", "http://postgres/", f"http://{address(INTERNAL)}/", "http://1.1.1.1/", "http://example.com/"):
        assert "error" in json.loads(inside(FETCH, url, "")), url
    shown = docker("logs", RUNNER)
    assert "finished" in shown and PASSWORD not in shown and TOKEN not in shown


def test_runner_container_is_locked_down(client):
    status = inside("print(open('/proc/1/status').read())")
    assert "Uid:\t65534" in status and "CapEff:\t0000000000000000" in status and "NoNewPrivs:\t1" in status
    attempt = "import sys\ntry: open(sys.argv[1], sys.argv[2]).read(1)\nexcept OSError as e: print(e.strerror)"
    assert inside(attempt, "/app/x", "w") == "Read-only file system"
    assert inside(attempt, "/tmp/x", "w") == "Read-only file system"
    # A job runs as the same user as the service, which knows the token.
    assert inside(attempt, "/proc/1/environ", "rb") == "Permission denied"
    assert inside(attempt, "/proc/1/mem", "rb") == "Permission denied"
    script = "import os, subprocess\nopen('/work/x', 'w').write('#!/bin/sh')\nos.chmod('/work/x', 0o755)\ntry: subprocess.run(['/work/x'])\nexcept OSError as e: print(e.strerror)\nos.remove('/work/x')"
    assert inside(script) == "Permission denied"
    host = json.loads(docker("inspect", "-f", "{{json .HostConfig}}", RUNNER))
    assert host["Memory"] == 1024 * 1024 * 1024 and host["PidsLimit"] == 128 and host["NanoCpus"] == 2_000_000_000
    assert not host["PortBindings"] and not host["Privileged"]


async def test_cancelled_job_is_gone_within_seconds(client):
    work = asyncio.create_task(client.execute(request({"do": "hang"})))
    await wait_for_job()
    started = time.monotonic()
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)
    while leftovers() != ([], "[]"):
        assert time.monotonic() - started < 7, leftovers()  # plus at most 3 s until the worker notices


async def test_files_leave_the_runner_and_nothing_stays(client):
    body = get("http://shop/")
    body["cases"][0]["save"] = "text"
    output = await client.execute(request(body))
    assert output.files == {"response-1": b"shop"} and output.result.artifacts[0].size_bytes == 4
    assert inside("import os; print(os.listdir('/work'))") == "[]"


async def test_api_test_engine_works_in_the_image(client):
    """The image has everything it needs, and the login only goes where it may."""
    step = {"operation": "read", "method": "GET", "path": "/", "status": ["200"], "auth": ["token"]}
    case = {"title": "t", "origin": "model"}
    body = {
        "base_url": "http://shop", "auth": {"token": {"credential": "login", "kind": "bearer"}},
        "operations": {"read": {"responses": {"200": {"json_schema": {"type": "object"}}}}},
        "cases": [{**case, "id": "text", "steps": [step]}, {**case, "id": "status", "steps": [{**step, "operation": "other"}]}],
    }  # fmt: skip
    body["operations"]["other"] = {"responses": {}}
    job = request(body)
    job = job.model_copy(update={"plan": TestPlan(format_version="1.0", case_ids=("text", "status"), body=body)})
    output = await client.execute(job)
    text, status = output.result.cases
    assert status.status is CaseStatus.PASSED, status.failure
    assert text.status is CaseStatus.FAILED and "is not valid JSON" in text.failure.message
    [evidence] = output.files.values()
    assert b'"status": 200' in evidence and PASSWORD.encode() not in evidence
    job = request({**body, "base_url": "http://postgres"}, "http://postgres").model_copy(update={"plan": TestPlan(format_version="1.0", case_ids=("text", "status"), body={**body, "base_url": "http://postgres"})})
    assert {c.status for c in (await client.execute(job)).result.cases} == {CaseStatus.ERROR}


async def test_job_that_needs_too_much_memory_fails_alone(client):
    before = docker("inspect", "-f", "{{.State.StartedAt}} {{.RestartCount}}", RUNNER)
    other = asyncio.create_task(client.execute(request({"do": "hang"})))
    await wait_for_job()
    adjust = "import os; print(sorted(open(f'/proc/{p}/oom_score_adj').read().strip() for p in os.listdir('/proc') if p.isdigit() and int(p) != os.getpid()))"
    assert inside(adjust) == "['0', '800', '800', '800']"  # the service, the job and its two processes
    for _ in range(3):
        ends = await asyncio.gather(*(client.execute(request({"do": "eat_memory"})) for _ in range(3)), return_exceptions=True)
        assert [str(end) for end in ends] == ["The job ended without a result (JOB_CRASHED)."] * 3
        assert not other.done(), "a job took another one down"
    events = inside("print(open('/sys/fs/cgroup/memory.events').read())").splitlines()
    assert "oom_kill 0" in events, "the jobs reached the container's limit"
    other.cancel()
    await asyncio.gather(other, return_exceptions=True)
    assert (await client.execute(request(get("http://shop/")))).result.status is ExecutionStatus.COMPLETED
    assert docker("inspect", "-f", "{{.State.StartedAt}} {{.RestartCount}}", RUNNER) == before


async def test_killed_runner_loses_the_job_and_starts_clean(client):
    work = asyncio.create_task(client.execute(request({"do": "hang"})))
    await wait_for_job()
    docker("kill", RUNNER)
    with pytest.raises(RunnerLostError):
        await asyncio.wait_for(work, 20)
    docker("start", RUNNER)
    for _ in range(40):
        if docker("inspect", "-f", "{{.State.Health.Status}}", RUNNER) == "healthy":
            break
        await asyncio.sleep(0.5)
    assert leftovers() == ([], "[]")
    assert (await client.execute(request(get("http://shop/")))).result.status is ExecutionStatus.COMPLETED
