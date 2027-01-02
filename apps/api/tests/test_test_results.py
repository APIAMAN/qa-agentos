"""Stored test results: tables, API and the ``tests`` section of reports."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Dict

import pytest
from qa_agentos.execution_contracts import (
    CaseFailure,
    CaseResult,
    CaseStatus,
    ExecutionRequest,
    ExecutionResult,
    FailureCategory,
)
from qa_agentos.models.domain import Run, TestCaseResult, TestExecution
from qa_agentos.modules.reports.html import render_report_html
from qa_agentos.modules.reports.service import validate_report
from qa_agentos.runtime.testruns import EngineFailedError
from sqlalchemy import func, select
from test_api_key_security import make_key, make_project
from test_m3_reliability import FakeGateway, _cleanup, always, env, load  # noqa: F401 (fixtures)
from test_report_export import FakeStorage, fake_storage
from test_run_engine_safety import approvals, decide, no_dispatch  # noqa: F401
from test_test_run_graph import (
    MAY_WRITE,
    READ,
    WRITE,
    FakeEngine,
    completed,
    crash_in,
    failed,
    go,
    new_run,
    passed,
    quick_checks,  # noqa: F401
    waiting_run,
)


@pytest.fixture
async def key(env, pg_session) -> Dict[str, str]:  # noqa: F811
    return await make_key(pg_session, env["project"], ["runs:read", "artifacts:write"])


async def results(client: Any, run_id: uuid.UUID, headers: Dict[str, str], query: str = "") -> Any:
    response = await client.get(f"/v1/runs/{run_id}/test-results{query}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def report(client: Any, run_id: uuid.UUID, headers: Dict[str, str]) -> Any:
    response = await client.get(f"/v1/runs/{run_id}/report", headers=headers)
    assert response.status_code == 200, response.text
    validate_report(response.json())
    return response.json()


def one_failed() -> Any:
    async def work(request: ExecutionRequest) -> ExecutionResult:
        return completed(request, failed("TC-2"), passed("TC-1"))  # reported out of order

    return work


async def test_results_are_stored_and_returned_in_plan_order(env, pg_client, key):  # noqa: F811
    run_id, engine = await new_run(env), FakeEngine(work=one_failed())
    await go(env, run_id, engine, FakeGateway(always(READ)))
    body = await results(pg_client, run_id, key)
    [execution] = body["executions"]
    assert execution["id"] == str(engine.requests[0].execution_id)
    assert (execution["status"], execution["verdict"], execution["counts"]) == ("completed", "failed", {"passed": 1, "failed": 1})
    assert (execution["target_id"], execution["target_name"]) == (str(engine.target.target_id), "Shop staging")
    assert execution["finished_at"] >= execution["started_at"]
    assert [(c["case_id"], c["title"], c["status"]) for c in body["items"]] == [
        ("TC-1", "GET /users", "passed"), ("TC-2", "GET /", "failed"),
    ]
    assert body["items"][1]["failure"] == {"category": "assertion", "message": "expected 200, got 500"}
    assert body["items"][1]["assertions"] == [{"assertion_id": "a1", "passed": False, "message": ""}]

    only_failed = await results(pg_client, run_id, key, "?status=failed")
    assert ([c["case_id"] for c in only_failed["items"]], only_failed["total"]) == (["TC-2"], 1)
    page = await results(pg_client, run_id, key, "?limit=1&offset=1")
    assert ([c["case_id"] for c in page["items"]], page["total"]) == (["TC-2"], 2)
    assert (await pg_client.get(f"/v1/runs/{run_id}/test-results?status=nope", headers=key)).status_code == 422


async def test_access_and_runs_without_tests(env, pg_client, pg_session, key):  # noqa: F811
    run_id = await new_run(env)
    body = await results(pg_client, run_id, key)
    assert (body["executions"], body["items"], body["total"]) == ([], [], 0)
    url = f"/v1/runs/{run_id}/test-results"
    assert (await pg_client.get(url)).status_code == 401
    assert (await pg_client.get(url, headers=await make_key(pg_session, env["project"], ["runs:create"]))).status_code == 403
    stranger = await make_key(pg_session, await make_project(pg_session), ["*"])
    assert (await pg_client.get(url, headers=stranger)).status_code == 404


@pytest.mark.parametrize("outcome,verdict", [("passes", "passed"), ("fails", "failed"), ("errors", "inconclusive")])
async def test_report_headline_is_what_the_tests_found(env, pg_client, key, outcome, verdict):  # noqa: F811
    async def work(request: ExecutionRequest) -> ExecutionResult:
        second = {
            "passes": passed("TC-2"),
            "fails": failed("TC-2"),
            "errors": CaseResult(
                case_id="TC-2", status=CaseStatus.ERROR, duration_ms=1,
                failure=CaseFailure(category=FailureCategory.NETWORK, message="<script>alert(1)</script>"),
            ),
        }[outcome]
        return completed(request, passed("TC-1"), second)

    run_id = await new_run(env)
    await go(env, run_id, FakeEngine(work=work), FakeGateway(always(READ)))
    data = await report(pg_client, run_id, key)
    assert (data["schema_version"], data["run"]["status"], data["run"]["verdict"]) == ("1.2", "succeeded", verdict)
    assert data["tests"]["verdict"] == verdict and len(data["tests"]["cases"]) == 2
    page = render_report_html(data)
    assert f'<span class="badge {verdict}">{verdict}</span>' in page and "Test results" in page and "GET /users" in page
    assert "<script>" not in page

    storage = FakeStorage()
    with fake_storage(storage):
        exported = await pg_client.post(f"/v1/runs/{run_id}/report:export", headers=key)
        again = await pg_client.post(f"/v1/runs/{run_id}/report:export", headers=key)
    assert (exported.status_code, again.status_code, exported.json()["verdict"]) == (201, 200, verdict)


async def test_planned_cases_are_visible_while_running_and_after_a_cancel(env, pg_client, pg_session, key, quick_checks):  # noqa: F811
    entered = asyncio.Event()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError

    run_id = await new_run(env)
    task = asyncio.create_task(go(env, run_id, FakeEngine(work=work), FakeGateway(always(READ))))
    await asyncio.wait_for(entered.wait(), 20)
    body = await results(pg_client, run_id, key)
    assert (body["executions"][0]["status"], body["executions"][0]["counts"]) == ("running", {"pending": 2})
    assert (await report(pg_client, run_id, key))["run"]["verdict"] == "incomplete"

    async with env["sf"]() as s:
        run = await s.get(Run, run_id)
        run.status = "cancelled"
        await s.commit()
    await asyncio.wait_for(task, 20)
    pg_session.expire_all()
    body = await results(pg_client, run_id, key)
    assert (body["executions"][0]["status"], body["executions"][0]["verdict"]) == ("interrupted", None)
    data = await report(pg_client, run_id, key)
    assert (data["run"]["verdict"], data["tests"]["status"], data["tests"]["verdict"]) == ("cancelled", "interrupted", None)


@pytest.mark.parametrize("how", ["crash", "error"])
async def test_every_start_of_read_only_tests_is_kept(env, pg_client, key, how):  # noqa: F811
    entered = asyncio.Event()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        if len(engine.requests) > 1:
            return completed(request)
        entered.set()
        if how == "error":
            raise ConnectionError("gone")
        await asyncio.Event().wait()
        raise AssertionError

    engine, gateway = FakeEngine(work=work), FakeGateway(always(READ))
    run_id = await new_run(env)
    if how == "crash":
        await crash_in(env, run_id, engine, gateway, entered)
    else:
        with pytest.raises(EngineFailedError):
            await go(env, run_id, engine, gateway)
    await go(env, run_id, engine, gateway, attempt=2)
    body = await results(pg_client, run_id, key)
    first, second = body["executions"]
    assert (first["status"], first["verdict"], first["counts"]) == ("interrupted" if how == "crash" else "failed", None, {"pending": 2})
    assert first["error"] == (None if how == "crash" else {"code": "ENGINE_ERROR", "message": "ConnectionError"})
    assert (second["attempt"], second["status"], second["verdict"]) == (2, "completed", "passed")
    assert {c["status"] for c in body["items"]} == {"passed"}
    assert (await report(pg_client, run_id, key))["tests"]["execution_count"] == 2


async def test_interrupted_tests_that_may_have_changed_data_are_inconclusive(env, pg_client, key, no_dispatch):  # noqa: F811
    entered = asyncio.Event()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError

    engine, gateway = FakeEngine(MAY_WRITE, work), FakeGateway(always(WRITE))
    run_id = await waiting_run(env, engine, gateway)
    await decide(env, (await approvals(env, run_id))[0].id, "approved")
    await crash_in(env, run_id, engine, gateway, entered, wf="wf-2")
    await go(env, run_id, engine, gateway, attempt=3, wf="wf-2")
    body = await results(pg_client, run_id, key)
    [execution] = body["executions"]
    assert (execution["status"], execution["verdict"], execution["counts"]) == ("failed", "inconclusive", {"inconclusive": 2})
    assert execution["error"]["code"] == "EXECUTION_INTERRUPTED"
    assert (await report(pg_client, run_id, key))["run"]["verdict"] == "inconclusive"


async def test_tables_match_the_output_and_disappear_with_the_run(env, pg_client, key):  # noqa: F811
    run_id = await new_run(env)
    await go(env, run_id, FakeEngine(work=one_failed()), FakeGateway(always(READ)))
    output = (await load(env, run_id))["run"].output_payload
    items = (await results(pg_client, run_id, key))["items"]
    assert [{k: v for k, v in c.items() if k not in ("title", "position")} for c in items] == json.loads(json.dumps(output["cases"]))
    async with env["sf"]() as s:
        await s.delete(await s.get(Run, run_id))
        await s.commit()
        execution_id = uuid.UUID(output["execution_id"])
        assert await s.get(TestExecution, execution_id) is None
        left = select(func.count()).select_from(TestCaseResult).where(TestCaseResult.execution_id == execution_id)
        assert (await s.execute(left)).scalar_one() == 0
