"""The HTTP engine in real job processes, behind the real egress proxy, against the demo shop."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List

import httpx
import pytest
from qa_agentos.execution_contracts import CaseStatus, ExecutionStatus, FailureCategory, HttpMethod, TestPlan
from qa_agentos.modules.api_specs.openapi import parse_openapi
from qa_agentos.modules.api_tests.engine import PlanningEngine
from qa_agentos.runner.engine import run_engine
from qa_agentos.runner.files import JobFiles
from qa_agentos.runner.http_checks import run_check, same
from qa_agentos.runner.http_engine import run_http
from qa_agentos.runner.http_plan import Check
from qa_agentos.runner.target import TargetResponse
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns.redaction import redact_result
from shop_support import (
    LOGINS,
    SEQUENCE_BUGS,
    SPEC_TEXT,
    credentials_for,
    policy_for,
    request_for,
    sequences,
    serving,
    shop,
    target_for,
)
from test_egress_proxy import running
from test_runner import runner

ROUTINE_BUGS = [b for b in ("price-as-text", "crash-at-maximum", "accepts-missing-name", "orders-without-login", "any-basic-login", "limit-ignored")]
SECRETS = [value for _, values in LOGINS.values() for value in values.values()]


def checked(target: Any, document: Any) -> TestPlan:
    return PlanningEngine(None, parse_openapi(SPEC_TEXT), {}).check_plan(document, target)  # type: ignore[arg-type]


@asynccontextmanager
async def platform(tmp_path: Path) -> AsyncIterator[Any]:
    async with running() as proxy, runner(tmp_path, proxy, RUNNER_ENABLE_PROBE="false") as found:
        yield found


async def test_healthy_shop_passes_every_case_with_all_kinds_of_login(tmp_path):
    with serving() as origin:
        target = target_for(origin)
        job = request_for(target, checked(target, sequences()))
        async with platform(tmp_path) as r:
            result = await r.client().execute(job)
        result.check_against(job)
        assert [(c.case_id, c.failure) for c in result.cases if c.status is not CaseStatus.PASSED] == []
        assert result.status is ExecutionStatus.COMPLETED and len(result.cases) > 50 and result.artifacts == ()
        assert not any(secret in r.shown() for secret in SECRETS)


@pytest.mark.parametrize("bug,case_id,message", [
    ("price-as-text", "getProduct.valid", "$.price: should match type"),
    ("crash-at-maximum", "createProduct.at-maximum-stock", "expected status 201, but got 500"),
    ("accepts-missing-name", "createProduct.missing-name", "but got 201"),
    ("orders-without-login", "listOrders.no-login", "but got 200"),
    ("any-basic-login", "getSalesReport.wrong-login", "but got 200"),
    ("limit-ignored", "listProducts.above-maximum-limit", "but got 200"),
    ("wrong-total", "model-01", "$.total should be 60, but is 20"),
    ("stock-not-reduced", "model-01", "$.stock should be 2, but is 5"),
    ("delete-keeps-product", "model-02", "expected status 404, but got 200"),
])  # fmt: skip
async def test_planted_bugs_are_found_with_request_and_response(tmp_path, bug, case_id, message):
    assert {bug} <= {*ROUTINE_BUGS, *SEQUENCE_BUGS}
    with serving(bug) as origin:
        target = target_for(origin)
        job = request_for(target, checked(target, sequences()))
        async with platform(tmp_path) as r:
            client = r.client()
            result = await client.execute(job)
        found = {c.case_id: c for c in result.cases}[case_id]
        assert found.status is CaseStatus.FAILED and message in found.failure.message
        [reference] = [a for a in result.artifacts if a.case_id == case_id]
        assert reference.sensitive
        evidence = json.loads(client.files[reference.name])
        assert evidence["case"] == case_id and evidence["steps"][-1]["request"]["url"].startswith(origin)
        assert evidence["steps"][-1]["response"]["status"] in (200, 201, 500) and "body" in evidence["steps"][-1]["response"]


# --------------------------------------------------------------------------- the engine alone, with scripted answers


class Script:
    """Stands in for ``TargetClient``. ``answer`` gives a response or raises."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.sent: List[Any] = []

    async def send(self, method: str, url: str, *, headers: Any = None, content: Any = None) -> TargetResponse:
        sent = SimpleNamespace(method=str(method), url=url, headers=dict(headers or {}), content=content)
        self.sent.append(sent)
        found = self.answer(sent, len(self.sent))
        if asyncio.iscoroutine(found):
            found = await found
        status, body, *more = found
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        return TargetResponse(status, httpx.Headers(more[0] if more else {}), data, 3)


ORIGIN = "http://127.0.0.1:8200"


def one(*steps: Dict[str, Any], responses: Any = None, auth: Any = None, **plan: Any) -> TestPlan:
    complete = [{"operation": "op", "method": "GET", "path": "/x", "status": ["200"], **s} for s in steps]
    body = {
        "base_url": ORIGIN + "/v1", "auth": auth or {}, "operations": {"op": {"responses": responses or {}}},
        "cases": [{"id": "c", "title": "t", "origin": "model", "steps": complete}], **plan,
    }  # fmt: skip
    return TestPlan(format_version="1.0", case_ids=tuple(c["id"] for c in body["cases"]), body=body)


async def run(tmp_path: Path, plan: TestPlan, answer: Any, target: Any = None, **limits: int) -> Any:
    target = target or target_for(ORIGIN)
    job, client = request_for(target, plan, **limits), Script(answer)
    folder = tmp_path / str(job.execution_id)
    folder.mkdir()
    files = JobFiles(folder, job.limits)
    result = redact_result(await run_engine(run_http, job, client, files), job)  # type: ignore[arg-type]
    result.check_against(job)
    evidence = [(folder / "artifacts" / a.name).read_text() for a in result.artifacts]
    return SimpleNamespace(case=result.cases[0], cases=result.cases, sent=client.sent, evidence=evidence, result=result)


async def test_each_login_is_sent_as_described(tmp_path):
    auth = {
        "h": {"credential": "shopKey", "kind": "api_key", "location": "header", "name": "X-K"},
        "q": {"credential": "shopKey", "kind": "api_key", "location": "query", "name": "key"},
        "c": {"credential": "shopKey", "kind": "api_key", "location": "cookie", "name": "sid"},
        "b": {"credential": "auditor", "kind": "basic"}, "t": {"credential": "staff", "kind": "bearer"},
    }  # fmt: skip
    steps = [{"auth": [name]} for name in auth] + [{"auth": ["h", "t"]}, {"auth": ["t"], "invalid_auth": True}]
    found = await run(tmp_path, one(*steps, auth=auth), lambda sent, n: (200, {}))
    assert found.case.status is CaseStatus.PASSED
    header, in_query, cookie, basic, bearer, both, made_up = found.sent
    assert header.headers["X-K"] == shop.API_KEY and in_query.url.endswith("/v1/x?key=demo-shop-key") and cookie.headers["Cookie"] == "sid=demo-shop-key"
    assert basic.headers["Authorization"].startswith("Basic ") and bearer.headers["Authorization"] == f"Bearer {shop.STAFF_TOKEN}"
    assert both.headers["X-K"] == shop.API_KEY and "Bearer" in both.headers["Authorization"]
    assert shop.STAFF_TOKEN not in json.dumps(made_up.headers) and made_up.headers["Authorization"].startswith("Bearer ")


async def test_oauth_token_is_fetched_once_reused_and_never_reported(tmp_path):
    token = "MARKED-access-token-91"
    auth = {"o": {"credential": "shopLogin", "kind": "oauth2_client", "token_url": ORIGIN + "/token", "scopes": ["a", "b"]}}

    def answer(sent: Any, n: int) -> Any:
        if sent.url.endswith("/token"):
            return (200, {"access_token": token, "expires_in": 300})
        return (200, {"echo": sent.headers["Authorization"], "path": token}, {"X-Echo": token}) if n < 4 else (500, f"oops {token}".encode())

    found = await run(tmp_path, one({"auth": ["o"]}, {"auth": ["o"]}, {"auth": ["o"], "checks": [{"path": "$.echo", "op": "equals", "value": "x"}]}, auth=auth), answer)
    assert [s.url.rpartition("/")[2] for s in found.sent] == ["token", "x", "x", "x"]
    assert found.sent[0].content == b"grant_type=client_credentials&scope=a+b" and found.sent[0].headers["Authorization"].startswith("Basic ")
    assert found.sent[1].headers["Authorization"] == f"Bearer {token}"
    assert found.case.status is CaseStatus.FAILED and found.evidence
    everything = found.result.model_dump_json() + "".join(found.evidence)
    assert token not in everything and shop.CLIENT_SECRET not in everything
    # The worker does not know this token, so messages have to be clean when they leave the runner.
    check = {"path": "$.echo", "op": "equals", "value": "x"}
    found = await run(tmp_path, one({"auth": ["o"], "checks": [check]}, auth=auth), answer)
    assert "[REDACTED_CREDENTIAL]" in found.case.failure.message and token not in found.result.model_dump_json()


@pytest.mark.parametrize("answers,category,message", [
    ([(401, {}), (401, {})], FailureCategory.AUTHENTICATION, "answered with status 401"),
    ([(200, {"token": "x"})], FailureCategory.AUTHENTICATION, "no usable access token"),
    ([(200, b"<html>")], FailureCategory.AUTHENTICATION, "no usable access token"),
    ([(200, {"access_token": "a\r\nb"})], FailureCategory.AUTHENTICATION, "no usable access token"),
])  # fmt: skip
async def test_failed_oauth_login_is_an_error_not_a_bug(tmp_path, answers, category, message):
    auth = {"o": {"credential": "shopLogin", "kind": "oauth2_client", "token_url": ORIGIN + "/token"}}
    found = await run(tmp_path, one({"auth": ["o"]}, auth=auth), lambda sent, n: answers[n - 1])
    assert found.case.status is CaseStatus.ERROR and found.case.failure.category is category and message in found.case.failure.message
    assert len(found.sent) == len(answers)


async def test_credentials_only_go_where_they_may(tmp_path):
    target = target_for(ORIGIN, "staff", policy=policy_for(ORIGIN, "http://127.0.0.1:9"))
    plan = one({"auth": ["t"]}, auth={"t": {"credential": "staff", "kind": "bearer"}}, base_url="http://127.0.0.1:9")
    found = await run(tmp_path, plan, lambda sent, n: (200, {}), target)
    assert found.sent == [] and found.case.failure.category is FailureCategory.POLICY_BLOCK
    missing = one({"auth": ["t"]}, auth={"t": {"credential": "other", "kind": "bearer"}})
    found = await run(tmp_path, missing, lambda sent, n: (200, {}), target)
    assert found.sent == [] and "'other' is not available" in found.case.failure.message


async def test_expired_credentials_are_not_sent(tmp_path, monkeypatch):
    target = target_for(ORIGIN, "staff")
    old = tuple(c.model_copy(update={"expires_at": utc_now() - timedelta(seconds=1)}) for c in credentials_for(target))
    monkeypatch.setattr("shop_support.credentials_for", lambda _: old)
    found = await run(tmp_path, one({"auth": ["t"]}, auth={"t": {"credential": "staff", "kind": "bearer"}}), lambda sent, n: (200, {}), target)
    assert found.sent == [] and "has expired" in found.case.failure.message


@pytest.mark.parametrize("method,failures,status,retries", [
    ("GET", 1, CaseStatus.PASSED, 1), ("GET", 2, CaseStatus.ERROR, 1), ("POST", 1, CaseStatus.ERROR, 0), ("DELETE", 1, CaseStatus.ERROR, 0),
])  # fmt: skip
async def test_only_harmless_requests_are_repeated(tmp_path, method, failures, status, retries):
    from qa_agentos.runner.target import RequestFailed

    def answer(sent: Any, n: int) -> Any:
        if n <= failures:
            raise RequestFailed(FailureCategory.NETWORK, "The request failed (ReadError).")
        return (200, {})

    found = await run(tmp_path, one({"method": method}), answer)
    assert (found.case.status, found.case.retries, len(found.sent)) == (status, retries, 1 + retries)


async def test_variables_keep_their_type_and_cannot_change_the_address(tmp_path):
    steps = [
        {"save": {"id": "$.id", "text": "$.text"}},
        {"method": "POST", "path": "/y/{{text}}", "query": [["q", "{{id}}&x"]], "headers": {"X-T": "{{id}}"}, "body": {"content_type": "application/json", "value": {"id": "{{id}}", "u": "{{unique}}"}}},
    ]  # fmt: skip
    found = await run(tmp_path, one(*steps), lambda sent, n: (200, {"id": 7, "text": "a/../b?c#d"}))
    assert found.case.status is CaseStatus.PASSED
    second = found.sent[1]
    assert second.url == ORIGIN + "/v1/y/a%2F..%2Fb%3Fc%23d?q=7%26x" and second.headers["X-T"] == "7"
    sent = json.loads(second.content)
    assert sent["id"] == 7 and len(sent["u"]) == 12
    for text, message in (("..", "would change the path"), ("a\r\nX-Evil: 1", "header X-T cannot be sent")):
        bad = [steps[0], {"path": "/y/{{text}}"}] if text == ".." else [steps[0], {"headers": {"X-T": "{{text}}"}}]
        found = await run(tmp_path, one(*bad), lambda sent, n, text=text: (200, {"id": 7, "text": text}))
        assert len(found.sent) == 1 and message in found.case.failure.message and found.case.status is CaseStatus.ERROR


async def test_form_bodies(tmp_path):
    body = {"content_type": "application/x-www-form-urlencoded", "value": {"a": "x y", "b": [1, 2], "c": True}}
    found = await run(tmp_path, one({"method": "POST", "body": body}), lambda sent, n: (200, {}))
    assert found.sent[0].content == b"a=x+y&b=1&b=2&c=true" and found.sent[0].headers["Content-Type"] == body["content_type"]


@pytest.mark.parametrize("responses,answer,message", [
    ({"200": {"json_schema": {"$ref": "#/$defs/P"}}}, (200, {"id": "x"}), "$.id: should match type \"integer\""),
    ({"200": {"json_schema": {"$ref": "#/$defs/P"}}}, (200, {}), "$: 'id' is a required property"),
    ({"200": {"json_schema": {"$ref": "#/$defs/P"}}}, (200, b"<html>"), "is not valid JSON"),
    ({"2XX": {"json_schema": {"type": "array"}}}, (200, {}), "should match type"),
    ({"201": {}}, (200, {}), "status 200 is not described"),
    ({"200": {"json_schema": {"$ref": "#/$defs/Gone"}}}, (200, {}), "could not be checked"),
    ({"200": {"json_schema": {"$ref": "https://evil.example/s.json"}}}, (200, {}), "could not be checked"),
    ({"200": {"json_schema": {"$ref": "#/$defs/Loop"}}}, (200, {}), "could not be checked"),
    ({"200": {"json_schema": {"$ref": "#/$defs/P"}}}, (200, {"id": 1}), None),
    ({"200": {}}, (200, b"anything"), None),
    ({}, (200, b""), None),
])  # fmt: skip
async def test_comparison_with_the_description(tmp_path, responses, answer, message):
    schemas = {"P": {"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}}, "Loop": {"$ref": "#/$defs/Loop"}}
    found = await run(tmp_path, one({}, responses=responses, schemas=schemas), lambda sent, n: answer)
    if message is None:
        assert found.case.status is CaseStatus.PASSED
        return
    assert found.case.status is CaseStatus.FAILED and message in found.case.failure.message
    assert "does not match the API description" in found.case.failure.message
    assert [(a.assertion_id, a.passed) for a in found.case.assertions] == [("s1.status", True), ("s1.description", False)]


async def test_undescribed_errors_and_head_are_not_findings(tmp_path):
    found = await run(tmp_path, one({"status": ["400", "422"]}, responses={"200": {}}), lambda sent, n: (422, b"x"))
    assert found.case.status is CaseStatus.PASSED
    found = await run(tmp_path, one({"method": "HEAD"}, responses={"200": {"json_schema": {"type": "object"}}}), lambda sent, n: (200, b""))
    assert found.case.status is CaseStatus.PASSED


async def test_how_outcomes_are_told_apart(tmp_path):
    login = {"auth": {"t": {"credential": "staff", "kind": "bearer"}}}
    found = await run(tmp_path, one({"auth": ["t"]}, **login), lambda sent, n: (401, {}))
    assert (found.case.status, found.case.failure.category) == (CaseStatus.FAILED, FailureCategory.AUTHENTICATION)
    found = await run(tmp_path, one({}), lambda sent, n: (429, {}))
    assert found.case.status is CaseStatus.ERROR and "limits the number of requests" in found.case.failure.message
    found = await run(tmp_path, one({}, {"path": "/never"}), lambda sent, n: (500, {}))
    assert found.case.status is CaseStatus.FAILED and len(found.sent) == 1 and found.case.failure.message.startswith("Step 1, GET /x: ")
    found = await run(tmp_path, one({"max_duration_ms": 2}), lambda sent, n: (200, {}))
    assert "took 3 ms, allowed are 2 ms" in found.case.failure.message
    found = await run(tmp_path, one({"save": {"a": "$.list"}}), lambda sent, n: (200, {"list": []}))
    assert "$.list has no value" in found.case.failure.message


async def test_one_broken_case_does_not_stop_the_others(tmp_path):
    def answer(sent: Any, n: int) -> Any:
        if n == 1:
            raise ValueError("MARKED")
        return asyncio.sleep(5, (200, {})) if n == 2 else (200, {})

    case = {"title": "t", "origin": "model", "steps": [{"operation": "op", "method": "GET", "path": "/x", "status": ["200"]}]}
    plan = one({}, cases=[{**case, "id": i} for i in "abc"])
    found = await run(tmp_path, plan, answer, case_timeout_ms=200, action_timeout_ms=200)
    assert [(c.status, c.failure and c.failure.category) for c in found.cases] == [
        (CaseStatus.ERROR, FailureCategory.INTERNAL), (CaseStatus.ERROR, FailureCategory.TIMEOUT), (CaseStatus.PASSED, None),
    ]  # fmt: skip
    assert "MARKED" not in found.result.model_dump_json()


async def test_evidence_and_messages_hide_secrets_and_survive_odd_text(tmp_path):
    answer = (200, {"password": "MARKED", "nested": [{"apiKey": "MARKED", "tokens": ["MARKED"]}], "odd": "\ud800\0", "me": shop.STAFF_TOKEN}, {"Set-Cookie": "MARKED", "X-Note": "kept"})
    steps = {"query": [["access_token", "MARKED"]], "checks": [{"path": "$.password", "op": "equals", "value": "x"}, {"path": "$.odd", "op": "equals", "value": "x"}]}
    found = await run(tmp_path, one(steps), lambda sent, n: answer)
    everything = found.result.model_dump_json() + found.evidence[0]
    assert "MARKED" not in everything and shop.STAFF_TOKEN not in everything and "kept" in found.evidence[0]
    assert found.case.failure.message.endswith("$.password is not as expected")
    assert "\0" not in found.case.assertions[2].message


async def test_large_answers(tmp_path):
    found = await run(tmp_path, one({"checks": [{"path": "$", "op": "exists"}]}), lambda sent, n: (200, b'"' + b"x" * 2_100_000 + b'"'))
    assert found.case.status is CaseStatus.FAILED and "larger than 2000000 bytes" in found.case.failure.message and len(found.evidence[0]) < 50_000


@pytest.mark.parametrize("op,value,found,expected", [
    ("equals", 1, 1.0, True), ("equals", True, 1, False), ("equals", 0.3, 0.1 + 0.2, True), ("equals", {"a": [1]}, {"a": [1]}, True), ("equals", None, None, True),
    ("not_equals", "a", "b", True), ("not_equals", 1, 1.0, False), ("exists", None, None, True), ("absent", None, 1, False),
    ("contains", "b", "abc", True), ("contains", 1, [1, 2], True), ("contains", True, [1], False), ("contains", "k", {"k": 1}, True), ("contains", "1", 1, False),
    ("at_least", 2, 2, True), ("at_least", 2, "3", False), ("at_most", 2, 3, False), ("length", 2, [1, 2], True), ("length", 2, 5, False),
])  # fmt: skip
def test_checks(op, value, found, expected):
    check = Check(path="$.v", op=op, value=value)
    assert run_check(check, value, httpx.Headers(), json.dumps({"v": found}).encode())[0] is expected
    if op != "absent":
        assert run_check(check, value, httpx.Headers(), b"{}")[0] is False


def test_header_checks_and_equality():
    headers = httpx.Headers({"Location": "/a/1"})
    assert run_check(Check(source="header", path="location", op="contains", value="/a/"), "/a/", headers, b"")[0]
    assert run_check(Check(source="header", path="x-gone", op="absent"), None, headers, b"")[0]
    assert not same([1, 2], [1]) and not same({"a": 1}, {"b": 1}) and not same("1", 1)


async def test_blocked_addresses_are_recorded_and_never_reached(tmp_path):
    """The name belongs to the target, but points to a cloud metadata address."""
    async with running() as proxy, runner(tmp_path, proxy, RUNNER_ENABLE_PROBE="false") as r:
        proxy.names["cloud.example.com"] = ["169.254.169.254"]
        target = target_for(ORIGIN).model_copy(update={"policy": policy_for("http://cloud.example.com", methods=(HttpMethod.GET,), writes=False), "credentials": ()})
        result = await r.client().execute(request_for(target, one({}, base_url="http://cloud.example.com")))
        assert result.cases[0].status is CaseStatus.ERROR and result.cases[0].failure.category is FailureCategory.POLICY_BLOCK
        assert "IP_ADDRESS_BLOCKED" in result.cases[0].failure.message and proxy.target.received == []


async def test_a_pattern_that_never_ends_only_costs_its_own_job(tmp_path):
    """A description may contain a pattern that takes years on the right text. It only runs in the job's process."""
    body = {"content_type": "application/json", "value": {"name": "a" * 60 + "!", "price": 1}}
    create = {"method": "POST", "path": "/products", "status": ["201"], "body": body, "auth": ["k"]}
    responses = {"201": {"json_schema": {"properties": {"name": {"pattern": "^(a+)+$"}}}}}
    with serving() as origin:
        target = target_for(origin)
        plan = {"auth": {"k": {"credential": "shopKey", "kind": "api_key", "location": "header", "name": "X-Shop-Key"}}, "base_url": origin + "/v1"}
        slow = request_for(target, one(create, responses=responses, **plan), job_timeout_ms=3000, case_timeout_ms=3000, action_timeout_ms=3000)
        fine = request_for(target, one({"path": "/products"}, base_url=origin + "/v1"))
        async with platform(tmp_path) as r:
            started = time.monotonic()
            stuck = asyncio.create_task(r.client().execute(slow))
            await asyncio.sleep(1)
            assert (await r.client().execute(fine)).cases[0].status is CaseStatus.PASSED
            [ended] = await asyncio.gather(stuck, return_exceptions=True)
            assert type(ended) is TimeoutError, ended  # which the run graph records as timed out
            assert time.monotonic() - started < 15
            await r.idle()
