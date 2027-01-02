"""API test runs from upload to saved suite: real agent, database, worker, runner, egress proxy and demo shop.

Only the model is scripted.
"""

from __future__ import annotations

import asyncio
import json
import uuid
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List, Optional

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from qa_agentos.core.agent_kinds import needs_model
from qa_agentos.core.config import settings
from qa_agentos.core.database import get_db
from qa_agentos.main import app
from qa_agentos.models.domain import (
    AgentDefinition,
    AgentVersion,
    Artifact,
    ModelCatalog,
    Run,
    TestSuite,
    ToolDefinition,
)
from qa_agentos.modules.api_tests.engine import ApiTestEngine, test_engines
from qa_agentos.modules.targets.store import DatabaseTargetStore
from qa_agentos.modules.test_results.junit import junit_xml
from qa_agentos.modules.test_results.schemas import CaseView, ExecutionView
from qa_agentos.registry.sync import sync_registries
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns import EngineFailedError, EngineNotStartedError
from qa_agentos.workers import main as worker_module
from shop_support import LOGINS, SPEC_TEXT, sequences, serving, step
from sqlalchemy import delete, select, text, update
from test_api_key_security import make_key, make_project
from test_egress_proxy import KEY, running
from test_m3_reliability import FakeGateway, _cleanup, always, env, load, run_worker  # noqa: F401 (fixtures)
from test_report_export import FakeStorage
from test_run_engine_safety import approvals, decide, no_dispatch  # noqa: F401
from test_runner import runner
from test_test_files import storage  # noqa: F401 (fixture, used by every test)

SECRETS = [value for _, values in LOGINS.values() for field, value in values.items() if field not in ("username", "client_id")]
SCOPES = ["targets:read", "targets:write", "credentials:write", "specs:read", "specs:write", "suites:read", "suites:write", "runs:create", "runs:read"]


async def no_model(i: int, body: Any) -> Any:
    raise AssertionError("no model call expected")


@pytest.fixture
async def agents(env) -> AsyncIterator[None]:  # noqa: F811
    """The agents as they are shipped. Removed again, because other tests share the database."""
    tables = (AgentVersion, AgentDefinition, ToolDefinition, ModelCatalog)
    async with env["sf"]() as s:
        before = {t: set((await s.execute(select(t.id))).scalars()) for t in tables}
        await sync_registries(s)
        await s.commit()
    yield
    async with env["sf"]() as s:
        await s.execute(text("SET LOCAL lock_timeout = '5s'"))
        await s.execute(text("TRUNCATE TABLE runs CASCADE"))
        for table in tables:
            await s.execute(delete(table).where(table.id.not_in(before[table] or {uuid.uuid4()})))
        await s.commit()


class Lab:
    """One project with the demo shop as its target."""

    def __init__(self, env: Any, client: Any, headers: Dict[str, str], engine: Any) -> None:  # noqa: F811
        self.env, self.client, self.headers, self.engine = env, client, headers, engine
        self.target_id = self.spec_id = ""

    async def post(self, path: str, body: Any, status: int = 201) -> Any:
        answer = await self.client.post(f"/v1{path}", json=body, headers=self.headers)
        assert answer.status_code == status, answer.text
        return answer.json()

    async def get(self, path: str) -> Any:
        answer = await self.client.get(f"/v1{path}", headers=self.headers)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def add_target(self, origin: str, name: str = "Shop", **changes: Any) -> str:
        values = {"allowed_methods": ["GET", "POST", "DELETE"], "allow_state_changes": True, **changes}
        target = await self.post("/targets", {"name": name, "environment": "local", "allowed_origins": [origin], "allow_private_network": True, **values})
        for login, (kind, secrets) in LOGINS.items():
            await self.post(f"/targets/{target['id']}/credentials", {"name": login, "kind": kind.value, "values": secrets})
        return str(target["id"])

    async def start(self, status: int = 202, **values: Any) -> Any:
        return await self.post("/runs", {"agent": "api-tester", "input": {"target_id": self.target_id, "api_spec_id": self.spec_id, **values}}, status)

    async def work(self, run_id: str, script: Any = no_model, attempt: int = 1, engine: Any = None) -> FakeGateway:
        gateway = FakeGateway(script)
        await run_worker(
            self.env, uuid.UUID(run_id), gateway, attempt=attempt, wf="wf-1",
            test_engines={"api_test": engine or self.engine}, target_store=DatabaseTargetStore(),
        )  # fmt: skip
        return gateway

    async def approve(self, run_id: str) -> str:
        [approval] = [a for a in await approvals(self.env, uuid.UUID(run_id)) if a.status == "pending"]
        assert await decide(self.env, approval.id, "approved") == "approved"
        return str(approval.prompt_text)

    async def run(self, run_id: str) -> Run:
        return (await load(self.env, uuid.UUID(run_id)))["run"]


@pytest.fixture
async def db(env, agents) -> AsyncIterator[Any]:  # noqa: F811
    """A session that really commits: the worker uses its own."""
    async with env["sf"]() as session:
        yield session


@pytest.fixture
async def http(env, agents) -> AsyncIterator[AsyncClient]:  # noqa: F811
    async def session() -> AsyncIterator[Any]:
        async with env["sf"]() as s:
            yield s

    app.dependency_overrides[get_db] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
async def lab_for(env, agents, http, db, no_dispatch, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "TARGET_CREDENTIALS_KEY", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(settings, "ALLOW_PRIVATE_TARGETS", True)
    monkeypatch.setattr(settings, "RUN_CHECK_INTERVAL_SECONDS", 0.2)
    headers = await make_key(db, env["project"], SCOPES)

    @asynccontextmanager
    async def open_lab(*bugs: str) -> AsyncIterator[Lab]:
        folder = tmp_path / uuid.uuid4().hex
        folder.mkdir()
        with serving(*bugs) as origin:
            async with running() as proxy, runner(folder, proxy, RUNNER_ENABLE_PROBE="false") as found:
                lab = Lab(env, http, headers, ApiTestEngine(_Plain(found)))
                lab.origin = origin  # type: ignore[attr-defined]
                lab.runner = found  # type: ignore[attr-defined]
                lab.target_id = await lab.add_target(origin)
                lab.spec_id = (await lab.post("/api-specs", {"name": "Shop", "document": SPEC_TEXT}))["id"]
                yield lab

    return open_lab


class _Plain:
    """The normal client: the one of ``test_runner`` returns only the result."""

    def __init__(self, found: Any) -> None:
        from qa_agentos.runtime.testruns.runner_client import RunnerClient
        from test_runner import TOKEN

        self._client = RunnerClient(found.url, SecretStr(TOKEN), KEY)

    async def execute(self, request: Any) -> Any:
        async with asyncio.timeout(30):
            return await self._client.execute(request)


async def outcome(lab: Lab, run_id: str) -> Dict[str, str]:
    body = await lab.get(f"/runs/{run_id}/test-results?limit=500")
    return {case["case_id"]: case["status"] for case in body["items"]}


async def everything_stored(env: Any, stored_files: FakeStorage) -> str:  # noqa: F811
    """Every table, with its text and JSON columns, and every stored file."""
    found: List[str] = []
    async with env["sf"]() as s:
        tables = (await s.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).scalars().all()
        for table in tables:
            rows = await s.execute(text(f'SELECT t::text FROM "{table}" t'))
            found += [str(row) for row in rows.scalars()]
            if table.startswith("checkpoint"):
                # Binary columns print as hex.
                found += [bytes.fromhex(part).decode("latin-1") for row in found[-200:] for part in row.split("\\\\x")[1:] if len(part) % 2 == 0 and all(c in "0123456789abcdef" for c in part)]
    found += [data.decode("latin-1") for data, _ in stored_files.objects.values()]
    return "\n".join(found)


# --------------------------------------------------------------------------- the whole way


async def test_from_upload_to_saved_suite(lab_for, env, storage):  # noqa: F811
    async with lab_for("wrong-total", "orders-without-login") as lab:
        run_id = (await lab.start(instructions="Focus on orders"))["id"]
        gateway = await lab.work(run_id, always(sequences()))
        assert (await lab.run(run_id)).status == "waiting_for_approval"
        shown = await lab.approve(run_id)
        assert "POST /products, then POST /orders" in shown and "DELETE /products/{{product}}" in shown
        await lab.work(run_id)
        run = await lab.run(run_id)
        assert (run.status, run.output_payload["verdict"]) == ("succeeded", "failed"), run.error_message

        # One model call, with the operations but without any password.
        assert len(gateway.calls) == 1
        prompt = json.dumps(gateway.calls[0])
        assert "createOrder" in prompt and "Focus on orders" in prompt and "# API Tester" in prompt and not any(s in prompt for s in SECRETS)

        first = await outcome(lab, run_id)
        assert {case for case, status in first.items() if status != "passed"} == {"model-01", "listOrders.no-login", "listOrders.wrong-login"}
        async with env["sf"]() as s:
            files = (await s.execute(select(Artifact).where(Artifact.run_id == uuid.UUID(run_id)))).scalars().all()
        assert len(files) == 3 and all(f.sensitive for f in files)

        # JUnit
        junit = await lab.client.get(f"/v1/runs/{run_id}/test-results/junit", headers=lab.headers)
        root = ET.fromstring(junit.text)
        assert junit.headers["content-type"].startswith("application/xml") and root.attrib["failures"] == "3" and root.attrib["errors"] == "0"
        assert root.attrib["tests"] == str(len(first)) and len(root.findall(".//failure")) == 3

        # Saved, and run again twice without a model: same plan, same verdicts.
        suite = await lab.post("/test-suites", {"name": "Nightly", "run_id": run_id})
        assert (suite["version"], suite["case_count"]) == (1, len(first))
        for again in range(2):
            second_id = (await lab.post(f"/test-suites/{suite['id']}/runs", {}, 202))["id"]
            await lab.work(second_id)
            await lab.approve(second_id)
            await lab.work(second_id, attempt=1)
            assert await outcome(lab, second_id) == first, again
            second = await lab.run(second_id)
            assert second.resolved_models == {} and second.tokens_input == 0
            assert second.input_payload == {"target_id": lab.target_id, "suite_id": suite["id"]}
        newer = await lab.post("/test-suites", {"name": "Nightly", "run_id": second_id})
        assert (newer["version"], newer["plan_hash"]) == (2, suite["plan_hash"])
        listed = await lab.get("/test-suites")
        assert [(i["name"], i["version"]) for i in listed["items"]] == [("Nightly", 2)]
        detail = await lab.get(f"/test-suites/{suite['id']}")
        assert len(detail["cases"]) == len(first) and "model-01" in {c["case_id"] for c in detail["cases"]}

        # Nothing that was stored, logged or sent to the model has a password in it.
        stored = await everything_stored(env, storage)
        assert "listOrders.no-login" in stored and "demo-access-" not in stored
        assert [s for s in SECRETS if s in stored] == []
        assert not any(s in lab.runner.shown() for s in SECRETS)


async def test_healthy_shop_passes_and_read_only_needs_no_approval(lab_for, env):  # noqa: F811
    async with lab_for() as lab:
        lab.target_id = await lab.add_target(lab.origin, "Read only", allowed_methods=["GET"], allow_state_changes=False)
        run_id = (await lab.start(status=202, operations=["listProducts", "getProduct", "getMe", "createProduct"]))["id"]
        await lab.work(run_id, always({"cases": []}))
        run = await lab.run(run_id)
        assert (run.status, run.output_payload["verdict"]) == ("succeeded", "passed"), run.error_message
        body = await lab.get(f"/runs/{run_id}/test-results")
        assert body["notes"] == ["POST /products has no routine tests: the target does not allow the method POST"]


async def test_model_repairs_its_plan_and_a_hopeless_one_fails(lab_for, env):  # noqa: F811
    from test_m3_reliability import ok

    bad = {"cases": [{"title": "t", "steps": [step("getProduct", 200)]}]}

    async def second_time_right(i: int, body: Any) -> Any:
        if i == 1:
            assert "the path parameter 'productId' needs a value" in body["messages"][-1]["content"]
        return ok(bad if i == 0 else {"cases": []})

    async with lab_for() as lab:
        lab.target_id = await lab.add_target(lab.origin, "Read only", allowed_methods=["GET"], allow_state_changes=False)
        # Without the orders: their login needs POST, which this target does not allow.
        reading = {"operations": ["listProducts", "getProduct", "getMe"]}
        run_id = (await lab.start())["id"]
        await lab.work(run_id)
        assert (await lab.run(run_id)).error_code == "LOGIN_NOT_POSSIBLE"
        run_id = (await lab.start(**reading))["id"]
        assert len((await lab.work(run_id, second_time_right)).calls) == 2 and (await lab.run(run_id)).output_payload["verdict"] == "passed"
        run_id = (await lab.start(instructions="again", **reading))["id"]
        assert len((await lab.work(run_id, always(bad))).calls) == 3
        assert (await lab.run(run_id)).error_code == "PLAN_INVALID"


@pytest.mark.parametrize("values,code", [
    ({"operations": ["nope"]}, "OPERATION_NOT_FOUND"),
    ({"api_spec_id": str(uuid.uuid4())}, "API_SPEC_NOT_FOUND"),
    ({"base_url": "http://169.254.169.254"}, "BASE_URL_NOT_ALLOWED"),
    ({"token_url": "https://evil.example/token"}, "LOGIN_NOT_POSSIBLE"),
    ({"credentials": {"staff": "auditor"}}, "CREDENTIAL_CHOICE_INVALID"),
])  # fmt: skip
async def test_impossible_input_fails_clearly_without_a_model_call(lab_for, values, code):
    async with lab_for() as lab:
        run_id = (await lab.start(**values))["id"]
        await lab.work(run_id)
        run = await lab.run(run_id)
        assert (run.status, run.error_code) == ("failed", code)


async def test_input_rules(lab_for):
    async with lab_for() as lab:
        both = await lab.start(422, suite_id=str(uuid.uuid4()))
        assert both["error"]["code"] == "AGENT_INPUT_INVALID"
        for values in ({"target_id": lab.target_id}, {"target_id": lab.target_id, "api_spec_id": lab.spec_id, "saved_plan": {}}):
            await lab.post("/runs", {"agent": "api-tester", "input": values}, 422)
        assert needs_model("api_test", {"api_spec_id": "x"}) and not needs_model("api_test", {"suite_id": "x"})


async def test_projects_cannot_use_each_others_specs_and_suites(lab_for, env, http, db):  # noqa: F811
    other = await make_key(db, await make_project(db), SCOPES)
    async with lab_for() as lab:
        foreign_spec = (await http.post("/v1/api-specs", json={"name": "S", "document": SPEC_TEXT}, headers=other)).json()["id"]
        run_id = (await lab.start(api_spec_id=foreign_spec))["id"]
        await lab.work(run_id)
        assert (await lab.run(run_id)).error_code == "API_SPEC_NOT_FOUND"
        await lab.post("/test-suites", {"name": "x", "run_id": run_id}, 409)  # it never started a test

        run_id = (await lab.start(operations=["listProducts"]))["id"]
        await lab.work(run_id, always({"cases": []}))
        await lab.approve(run_id)
        await lab.work(run_id)
        suite_id = (await lab.post("/test-suites", {"name": "Mine", "run_id": run_id}))["id"]
        for method, path, body in (("get", f"/v1/test-suites/{suite_id}", None), ("post", f"/v1/test-suites/{suite_id}/runs", {}), ("post", "/v1/test-suites", {"name": "x", "run_id": run_id})):
            answer = await http.request(method, path, json=body, headers=other)
            assert answer.status_code == 404, path
        assert (await http.get(f"/v1/runs/{run_id}/test-results/junit", headers=other)).status_code == 404
        # Named directly in a run's input, too.
        foreign = await make_project(db)
        await db.execute(update(TestSuite).where(TestSuite.id == uuid.UUID(suite_id)).values(project_id=foreign.id))
        await db.commit()
        stolen = await lab.post("/runs", {"agent": "api-tester", "input": {"target_id": lab.target_id, "suite_id": suite_id}}, 202)
        await lab.work(stolen["id"])
        assert (await lab.run(stolen["id"])).error_code == "TEST_SUITE_NOT_FOUND"
        await db.execute(update(TestSuite).where(TestSuite.id == uuid.UUID(suite_id)).values(project_id=env["project"].id))
        await db.commit()
        reader = await make_key(db, env["project"], ["suites:read", "runs:read"])
        assert (await http.post(f"/v1/test-suites/{suite_id}/runs", json={}, headers=reader)).status_code == 403
        assert (await http.post("/v1/test-suites", json={"name": "x", "run_id": run_id}, headers=reader)).status_code == 403


async def test_repeated_suite_start_and_changed_target(lab_for, http):
    async with lab_for() as lab:
        run_id = (await lab.start(operations=["createProduct"]))["id"]
        await lab.work(run_id, always({"cases": []}))
        await lab.approve(run_id)
        await lab.work(run_id)
        suite_id = (await lab.post("/test-suites", {"name": "S", "run_id": run_id}))["id"]
        headers = {**lab.headers, "Idempotency-Key": "once"}
        answers = [await http.post(f"/v1/test-suites/{suite_id}/runs", json={}, headers=headers) for _ in range(2)]
        assert [a.status_code for a in answers] == [202, 200] and answers[0].json()["id"] == answers[1].json()["id"]
        # A target that no longer allows POST refuses the suite before anything is sent.
        answer = await http.patch(f"/v1/targets/{lab.target_id}", json={"allowed_methods": ["GET"], "allow_state_changes": False}, headers=lab.headers)
        assert answer.status_code == 200
        again = answers[0].json()["id"]
        await lab.work(again)
        run = await lab.run(again)
        assert (run.status, run.error_code) == ("failed", "PLAN_INVALID") and "does not allow the method POST" in json.dumps(run.error)


# --------------------------------------------------------------------------- crashes


class Breaking:
    """Passes the job on and then loses the answer, like a worker that is killed."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.started = inner, 0

    async def execute(self, request: Any) -> Any:
        self.started += 1
        await self.inner.execute(request)
        raise Killed


class Killed(BaseException):
    """Like a process that ends: no error handling sees it."""


async def test_changing_tests_never_run_twice_after_a_crash(lab_for):
    async with lab_for() as lab:
        run_id = (await lab.start(operations=["createProduct", "listProducts"]))["id"]
        await lab.work(run_id, always({"cases": []}))
        await lab.approve(run_id)
        breaking = Breaking(lab.engine._runner)
        with pytest.raises(Killed):
            await lab.work(run_id, engine=ApiTestEngine(breaking))
        assert breaking.started == 1
        await lab.work(run_id, attempt=2, engine=ApiTestEngine(breaking))
        run = await lab.run(run_id)
        assert breaking.started == 1 and run.output_payload["verdict"] == "inconclusive"
        assert set((await outcome(lab, run_id)).values()) == {"inconclusive"}


async def test_unreachable_runner_is_retried_because_nothing_has_started(lab_for):
    class Down:
        async def execute(self, request: Any) -> Any:
            raise EngineNotStartedError("down")

    async with lab_for() as lab:
        run_id = (await lab.start(operations=["createProduct"]))["id"]
        await lab.work(run_id, always({"cases": []}))
        await lab.approve(run_id)
        with pytest.raises(EngineFailedError):
            await lab.work(run_id, engine=ApiTestEngine(Down()))
        await lab.work(run_id, attempt=2)
        assert (await lab.run(run_id)).output_payload["verdict"] == "passed"


# --------------------------------------------------------------------------- wiring and JUnit


async def test_normal_workers_have_the_api_test_engine(monkeypatch):
    assert [*test_engines(settings)] == ["api_test"]
    seen: Dict[str, Any] = {}

    async def record(data: Any, ctx: Any, **values: Any) -> Any:
        seen.update(values)
        return {}

    monkeypatch.setattr(worker_module, "execute_agent_run", record)
    await worker_module.api_test_run_task.aio_mock_run(worker_module.AgentRunInput(run_id="x")) if hasattr(
        worker_module.api_test_run_task, "aio_mock_run"
    ) else await worker_module.api_test_run_task._task.fn(worker_module.AgentRunInput(run_id="x"), SimpleNamespace())
    assert isinstance(seen["test_engines"]["api_test"], ApiTestEngine)


def view(case_id: str, status: str, message: Optional[str] = None, **more: Any) -> CaseView:
    failure = {"category": "assertion", "message": message} if message else None
    return CaseView(case_id=case_id, position=1, title="GET /x <&>\x00", status=status, duration_ms=1500, failure=failure, assertions=[], retries=0, repairs=0, **more)


def test_junit_never_shows_an_unclear_case_as_passed():
    execution = ExecutionView(
        id=uuid.uuid4(), attempt=1, engine="http", target_id=uuid.uuid4(), target_name='Shop "1"', status="completed", verdict="failed",
        error=None, started_at=utc_now(), finished_at=None, counts={},
    )  # fmt: skip
    statuses = ["passed", "failed", "error", "inconclusive", "pending", "skipped"]
    root = ET.fromstring(junit_xml(execution, [view(f"op.{s}", s, "no \x1b[0m ]]> good" if s == "failed" else None) for s in statuses]))
    assert {k: root.attrib[k] for k in ("tests", "failures", "errors", "skipped", "time")} == {"tests": "6", "failures": "1", "errors": "3", "skipped": "1", "time": "9.000"}
    kinds = [[child.tag for child in case] for case in root.iter("testcase")]
    assert kinds == [[], ["failure"], ["error"], ["error"], ["error"], ["skipped"]]
    first = next(root.iter("testcase"))
    assert first.attrib["classname"] == "http.op" and first.attrib["name"] == "op.passed: GET /x <&>\ufffd"
    assert ET.fromstring(junit_xml(execution, []))[0].attrib["name"] == 'Shop "1"'
