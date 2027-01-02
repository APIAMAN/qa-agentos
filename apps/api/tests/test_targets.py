"""Test targets and credentials: the API, the encryption, and that no secret ever leaks."""

from __future__ import annotations

import base64
import json
import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, Dict, Iterator, List
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from pydantic import SecretStr
from qa_agentos.core.config import settings
from qa_agentos.execution_contracts import (
    ArtifactReference,
    ArtifactType,
    AssertionResult,
    CaseFailure,
    CaseResult,
    CaseStatus,
    ContractError,
    CredentialKind,
    ExecutionCredential,
    ExecutionError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
)
from qa_agentos.models.domain import Project, TargetCredential, TestTarget
from qa_agentos.modules.targets.encryption import CredentialCipher, CredentialDecryptionError, CredentialKeyError
from qa_agentos.modules.targets.rotate import reencrypt_all
from qa_agentos.modules.targets.store import DatabaseTargetStore
from qa_agentos.runtime.events import utc_now
from qa_agentos.runtime.testruns.redaction import PLACEHOLDER, redact_result
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs
from test_api_key_security import make_key, make_project, make_user
from test_m3_reliability import FakeGateway, _cleanup, always, env, load  # noqa: F401 (fixtures)
from test_run_engine_safety import approvals, decide, no_dispatch  # noqa: F401
from test_test_run_graph import (
    MAY_WRITE,
    READ,
    READ_ONLY,
    WRITE,
    FakeEngine,
    _request,
    completed,
    go,
    new_run,
    set_input,
)

PASSWORD = 'MARKED/pass"word&é-7731'
KEY_1, KEY_2 = Fernet.generate_key().decode(), Fernet.generate_key().decode()
STAGING = {"name": "Shop", "environment": "staging", "allowed_origins": ["https://shop.example.com"]}
BASIC = {"name": "login", "kind": "basic", "values": {"username": "tester", "password": PASSWORD}}
ALL = ["targets:read", "targets:write", "credentials:write"]


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setattr(settings, "TARGET_CREDENTIALS_KEY", SecretStr(KEY_1))
    monkeypatch.setattr(settings, "ALLOW_PRIVATE_TARGETS", False)


async def member(db: AsyncSession, *scopes: str) -> Dict[str, str]:
    return await make_key(db, await make_project(db), list(scopes) or ALL)


async def add(client: AsyncClient, headers: Dict[str, str], **fields: Any) -> str:
    response = await client.post("/v1/targets", json={**STAGING, **fields}, headers=headers)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def code(response: Any) -> Any:
    return response.status_code, response.json()["error"]["code"]


# --------------------------------------------------------------------------- API: targets


async def test_create_read_change_and_disable_a_target(client: AsyncClient, db_session: AsyncSession):
    headers = await member(db_session)
    target_id = await add(client, headers, allowed_origins=["https://SHOP.example.com:443/"], limits={"job_timeout_ms": 60000})
    url = f"/v1/targets/{target_id}"
    target = (await client.get(url, headers=headers)).json()
    assert target["allowed_origins"] == ["https://shop.example.com"]
    assert (target["allow_state_changes"], target["is_active"], target["limits"]["job_timeout_ms"]) == (False, True, 60000)

    changed = await client.patch(
        url, json={"allow_state_changes": True, "allowed_methods": ["POST", "GET"], "limits": {"case_timeout_ms": 20000}}, headers=headers
    )
    assert changed.json()["allowed_methods"] == ["GET", "POST"]
    assert (changed.json()["limits"]["case_timeout_ms"], changed.json()["limits"]["job_timeout_ms"]) == (20000, 60000)
    assert (await client.patch(url, json={"is_active": False}, headers=headers)).json()["is_active"] is False
    assert (await client.get("/v1/targets?is_active=true", headers=headers)).json()["total"] == 0
    assert [t["id"] for t in (await client.get("/v1/targets", headers=headers)).json()["items"]] == [target_id]
    assert (await client.delete(url, headers=headers)).status_code == 405


@pytest.mark.parametrize(
    "fields,error",
    [
        ({"allowed_origins": []}, "TARGET_INVALID"),
        ({"allowed_origins": ["https://user:pw@shop.example.com"]}, "TARGET_INVALID"),
        ({"allowed_origins": ["http://localhost:3000"]}, "TARGET_INVALID"),
        ({"allowed_origins": ["http://169.254.169.254"], "allow_private_network": True}, "TARGET_INVALID"),
        ({"allowed_origins": ["http://localhost:3000"], "allow_private_network": True}, "PRIVATE_TARGETS_DISABLED"),
        ({"allowed_methods": ["DELETE"]}, "TARGET_INVALID"),
        ({"limits": {"job_timeout_ms": 1}}, "TARGET_INVALID"),
        ({"limits": {"unknown": 1}}, "TARGET_INVALID"),
        ({"environment": "  "}, "REQUEST_INVALID"),
        ({"surprise": 1}, "REQUEST_INVALID"),
    ],
)
async def test_unsafe_targets_are_refused(client: AsyncClient, db_session: AsyncSession, fields: Any, error: str):
    headers = await member(db_session)
    assert code(await client.post("/v1/targets", json={**STAGING, **fields}, headers=headers)) == (422, error)
    target_id = await add(client, headers)
    assert code(await client.patch(f"/v1/targets/{target_id}", json=fields, headers=headers)) == (422, error)
    assert (await client.get(f"/v1/targets/{target_id}", headers=headers)).json()["allowed_origins"] == STAGING["allowed_origins"]


async def test_private_target_needs_the_server_setting(client: AsyncClient, db_session: AsyncSession, monkeypatch):
    headers = await member(db_session)
    monkeypatch.setattr(settings, "ALLOW_PRIVATE_TARGETS", True)
    private = {"allowed_origins": ["http://localhost:3000"], "allow_private_network": True}
    target_id = await add(client, headers, **private)
    monkeypatch.setattr(settings, "ALLOW_PRIVATE_TARGETS", False)
    url = f"/v1/targets/{target_id}"
    assert code(await client.patch(url, json={"allowed_methods": ["GET"]}, headers=headers)) == (422, "PRIVATE_TARGETS_DISABLED")
    assert (await client.patch(url, json={"is_active": False}, headers=headers)).status_code == 200
    assert code(await client.patch(url, json={"is_active": True}, headers=headers)) == (422, "PRIVATE_TARGETS_DISABLED")


async def test_names_are_unique_per_project(client: AsyncClient, db_session: AsyncSession):
    headers = await member(db_session)
    await add(client, headers)
    assert code(await client.post("/v1/targets", json=STAGING, headers=headers)) == (409, "CONFLICT")
    await add(client, await member(db_session))


# --------------------------------------------------------------------------- API: credentials


@pytest.mark.parametrize(
    "kind,values",
    [
        ("api_key", {"value": PASSWORD}),
        ("bearer", {"token": PASSWORD}),
        ("basic", {"username": "u", "password": PASSWORD}),
        ("oauth2_client", {"client_id": "c", "client_secret": PASSWORD}),
        ("login_form", {"username": "u", "password": PASSWORD}),
    ],
)
async def test_credentials_are_write_only(client: AsyncClient, db_session: AsyncSession, kind: str, values: Dict[str, str]):
    headers = await member(db_session)
    target_id = await add(client, headers)
    url = f"/v1/targets/{target_id}/credentials"
    with capture_logs() as logs:
        created = await client.post(url, json={"name": "main", "kind": kind, "values": values}, headers=headers)
        assert created.status_code == 201, created.text
        one = f"{url}/{created.json()['id']}"
        replaced = await client.put(one, json={"values": values}, headers=headers)
        listed = await client.get(url, headers=headers)
    assert "MARKED" not in created.text + replaced.text + listed.text + str(logs) and len(logs) == 2
    assert set(created.json()) == {"id", "target_id", "name", "kind", "origins", "created_at", "updated_at"}
    assert listed.json()["items"][0]["origins"] == STAGING["allowed_origins"]

    row = (await db_session.execute(select(TargetCredential))).scalar_one()
    assert "MARKED" not in row.encrypted_values
    stored = CredentialCipher(SecretStr(KEY_1)).decrypt(row.target_id, row.id, row.encrypted_values)
    assert {k: v.get_secret_value() for k, v in stored.items()} == values
    assert (await client.delete(one, headers=headers)).status_code == 204
    assert (await client.get(url, headers=headers)).json()["items"] == []


@pytest.mark.parametrize(
    "body",
    [
        {**BASIC, "values": {"password": PASSWORD}},
        {**BASIC, "values": {"username": "u", "password": PASSWORD + "\n"}},
        {**BASIC, "values": {"username": "u", "password": [PASSWORD]}},
        {**BASIC, "values": PASSWORD},
        {**BASIC, "kind": PASSWORD},
        {**BASIC, "name": PASSWORD},
        {**BASIC, "extra": PASSWORD},
        {**BASIC, "origins": ["https://evil.example.com"]},
        {**BASIC, "origins": []},
    ],
)
async def test_errors_never_repeat_the_secret(client: AsyncClient, db_session: AsyncSession, body: Any):
    headers = await member(db_session)
    url = f"/v1/targets/{await add(client, headers)}/credentials"
    response = await client.post(url, json=body, headers=headers)
    assert response.status_code == 422 and "MARKED" not in response.text
    broken = await client.post(url, content=json.dumps(body)[:-1], headers={**headers, "Content-Type": "application/json"})
    assert broken.status_code == 422 and "MARKED" not in broken.text


@pytest.mark.parametrize("value,message", [(None, "not set"), (SecretStr(" , "), "not set"), (SecretStr("MARKED-bad"), "key 1")])
async def test_without_a_usable_key_nothing_is_stored(client, db_session, monkeypatch, value, message):
    monkeypatch.setattr(settings, "TARGET_CREDENTIALS_KEY", value)
    headers = await member(db_session)
    response = await client.post(f"/v1/targets/{await add(client, headers)}/credentials", json=BASIC, headers=headers)
    assert code(response) == (503, "CREDENTIALS_NOT_CONFIGURED")
    assert message in response.text and "MARKED" not in response.text
    assert (await db_session.execute(select(TargetCredential))).first() is None


async def test_credential_rules(client: AsyncClient, db_session: AsyncSession):
    headers = await member(db_session)
    both = ["https://shop.example.com", "https://login.example.com"]
    target_id = await add(client, headers, allowed_origins=both)
    url = f"/v1/targets/{target_id}"
    first = {**BASIC, "origins": ["https://login.example.com"]}
    assert (await client.post(f"{url}/credentials", json=first, headers=headers)).status_code == 201
    assert code(await client.post(f"{url}/credentials", json=first, headers=headers)) == (409, "CONFLICT")
    # The address cannot be taken away from the credential that is sent there.
    assert code(await client.patch(url, json={"allowed_origins": both[:1]}, headers=headers)) == (409, "CONFLICT")
    assert sorted((await client.get(url, headers=headers)).json()["allowed_origins"]) == sorted(both)
    for i in range(19):
        assert (await client.post(f"{url}/credentials", json={**BASIC, "name": f"c{i}"}, headers=headers)).status_code == 201
    assert code(await client.post(f"{url}/credentials", json={**BASIC, "name": "one-more"}, headers=headers)) == (409, "CONFLICT")


async def test_projects_cannot_reach_each_other(client: AsyncClient, db_session: AsyncSession):
    owner, stranger = await member(db_session), await member(db_session)
    target_id, own_id = await add(client, owner), await add(client, stranger)
    created = await client.post(f"/v1/targets/{target_id}/credentials", json=BASIC, headers=owner)
    url, credential_id = f"/v1/targets/{target_id}", created.json()["id"]
    values = {"values": BASIC["values"]}
    for response in (
        await client.get(url, headers=stranger),
        await client.patch(url, json={"name": "mine"}, headers=stranger),
        await client.get(f"{url}/credentials", headers=stranger),
        await client.post(f"{url}/credentials", json=BASIC, headers=stranger),
        await client.put(f"{url}/credentials/{credential_id}", json=values, headers=stranger),
        await client.delete(f"{url}/credentials/{credential_id}", headers=stranger),
        await client.put(f"/v1/targets/{own_id}/credentials/{credential_id}", json=values, headers=stranger),
        await client.delete(f"/v1/targets/{own_id}/credentials/{credential_id}", headers=stranger),
    ):
        assert code(response) == (404, "NOT_FOUND")
    assert [t["id"] for t in (await client.get("/v1/targets", headers=stranger)).json()["items"]] == [own_id]
    project_id = (await client.get(url, headers=owner)).json()["project_id"]
    assert (await client.get(url, headers={**stranger, "X-Project-Id": project_id})).status_code in (403, 404)


async def test_scopes(client: AsyncClient, db_session: AsyncSession):
    project = await make_project(db_session)
    target_id = await add(client, await make_key(db_session, project, ALL))
    url, other = f"/v1/targets/{target_id}", uuid.uuid4()
    calls = [
        ("GET", "/v1/targets", "targets:read"),
        ("POST", "/v1/targets", "targets:write"),
        ("GET", url, "targets:read"),
        ("PATCH", url, "targets:write"),
        ("GET", f"{url}/credentials", "targets:read"),
        ("POST", f"{url}/credentials", "credentials:write"),
        ("PUT", f"{url}/credentials/{other}", "credentials:write"),
        ("DELETE", f"{url}/credentials/{other}", "credentials:write"),
    ]
    for scope in (*ALL, "runs:read"):
        headers = await make_key(db_session, project, [scope])
        for method, path, needed in calls:
            response = await client.request(method, path, json={}, headers=headers)
            assert (response.status_code == 403) is (scope != needed), (scope, method, path)
            assert (await client.request(method, path, json={})).status_code == 401
    user = {**await make_user(db_session), "X-Project-Id": str(project.id)}
    assert (await client.get(url, headers=user)).status_code == 200


# --------------------------------------------------------------------------- encryption


def test_value_only_opens_for_its_own_credential():
    target, credential, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cipher = CredentialCipher(SecretStr(KEY_1))
    token = cipher.encrypt(target, credential, {"token": SecretStr(PASSWORD)})
    assert cipher.decrypt(target, credential, token)["token"].get_secret_value() == PASSWORD
    for ids in ((other, credential), (target, other)):
        with pytest.raises(CredentialDecryptionError, match="different credential"):
            cipher.decrypt(*ids, token)
    for bad in (token[:-6] + "AAAA==", "é", ""):
        with pytest.raises(CredentialDecryptionError):
            cipher.decrypt(target, credential, bad)
    with pytest.raises(CredentialDecryptionError, match="different key"):
        CredentialCipher(SecretStr(KEY_2)).decrypt(target, credential, token)


def test_bad_key_is_not_shown():
    with pytest.raises(CredentialKeyError) as error:
        CredentialCipher(SecretStr(f"{KEY_1},MARKED"))
    assert "key 2" in str(error.value) and "MARKED" not in str(error.value)


async def test_key_rotation(pg_engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(pg_engine, expire_on_commit=False)
    project_id, target_id = await stored_target(factory)
    try:
        both = SecretStr(f"{KEY_2},{KEY_1}")
        later = utc_now() + timedelta(minutes=5)
        async with factory() as s:
            assert len(await DatabaseTargetStore(keys=both).load_credentials(s, target_id, later)) == 1
        assert await reencrypt_all(factory, CredentialCipher(both)) >= 1
        async with factory() as s:
            [credential] = await DatabaseTargetStore(keys=SecretStr(KEY_2)).load_credentials(s, target_id, later)
        assert credential.values["password"].get_secret_value() == PASSWORD and credential.expires_at == later
        with pytest.raises(CredentialDecryptionError):
            await reencrypt_all(factory, CredentialCipher(SecretStr(KEY_1)))
    finally:
        await drop_project(factory, project_id)


# --------------------------------------------------------------------------- cleaning results


def secret_request(kind: CredentialKind = CredentialKind.BASIC, **values: str) -> ExecutionRequest:
    request = _request("A")
    credential = ExecutionCredential(
        name="login", kind=kind, origins=READ_ONLY.allowed_origins, expires_at=utc_now(),
        values={k: SecretStr(v) for k, v in (values or BASIC["values"]).items()},  # type: ignore[attr-defined]
    )
    return request.model_copy(update={"credentials": (credential,)})


def leaking(request: ExecutionRequest, message: str) -> ExecutionResult:
    case = CaseResult(
        case_id="A", status=CaseStatus.FAILED, duration_ms=1,
        assertions=(AssertionResult(assertion_id="a1", passed=False, message=message),),
        failure=CaseFailure(category=FailureCategory.ASSERTION, message=message),
    )
    return completed(request, case).model_copy(
        update={"status": ExecutionStatus.FAILED, "error": ExecutionError(code="X", message=message)}
    )


def test_result_is_cleaned_in_every_message_and_encoding():
    from urllib.parse import quote, quote_plus

    pair = base64.b64encode(f"tester:{PASSWORD}".encode()).decode()
    for form in (
        PASSWORD, json.dumps(PASSWORD)[1:-1], quote(PASSWORD), quote(PASSWORD, safe="").lower().replace("marked", "MARKED"),
        quote_plus(PASSWORD), base64.b64encode(PASSWORD.encode()).decode().rstrip("="), pair, pair.rstrip("="),
        base64.b64encode(f"tester:{PASSWORD}".encode("latin-1")).decode(),
    ):
        request = secret_request()
        result = redact_result(leaking(request, f"sent <{form}> twice <{form}>"), request)
        clean = f"sent <{PLACEHOLDER}> twice <{PLACEHOLDER}>"
        assert (result.cases[0].assertions[0].message, result.cases[0].failure.message, result.error.message) == (clean,) * 3, form  # type: ignore[union-attr]
        result.check_against(request)


def test_cleaning_keeps_messages_valid_and_short_names_readable():
    request = secret_request(username="qa", password="a")
    result = redact_result(leaking(request, "qa " + "a" * 1997), request)
    assert ExecutionResult.from_json(json.dumps(result.model_dump(mode="json"))) == result
    assert result.error is not None and len(result.error.message) == 2000
    request = secret_request(username="qa", password="long-secret")
    assert redact_result(leaking(request, "qa team"), request).error.message == "qa team"  # type: ignore[union-attr]


def test_secret_in_an_identifier_refuses_the_result():
    request = secret_request(CredentialKind.BEARER, token="MARKED-token")
    artifact = ArtifactReference(
        name="MARKED-token.png", artifact_type=ArtifactType.SCREENSHOT, content_type="image/png", size_bytes=1,
        sha256="0" * 64, sensitive=False,
    )
    with pytest.raises(ContractError) as error:
        redact_result(completed(request).model_copy(update={"artifacts": (artifact,)}), request)
    assert "MARKED" not in str(error.value)


# --------------------------------------------------------------------------- test runs


async def stored_target(factory: Any, policy: Any = READ_ONLY, project_id: Any = None) -> Any:
    target_id, credential_id = uuid.uuid4(), uuid.uuid4()
    async with factory() as s:
        if project_id is None:
            project_id = (await make_project(s)).id
        s.add(
            TestTarget(
                id=target_id, project_id=project_id, name=f"Shop {target_id.hex[:6]}", environment="staging",
                policy=policy.model_dump(mode="json"), limits={}, is_active=True,
            )
        )
        await s.flush()
        s.add(
            TargetCredential(
                id=credential_id, target_id=target_id, name="login", kind="basic", origins=list(policy.allowed_origins),
                encrypted_values=CredentialCipher(SecretStr(KEY_1)).encrypt(
                    target_id, credential_id, {k: SecretStr(v) for k, v in BASIC["values"].items()}  # type: ignore[attr-defined]
                ),
            )
        )
        await s.commit()
    return project_id, target_id


async def drop_project(factory: Any, project_id: uuid.UUID) -> None:
    async with factory() as s:
        await s.delete(await s.get(Project, project_id))
        await s.commit()


async def targeted_run(env, policy=READ_ONLY):  # noqa: F811
    _, target_id = await stored_target(env["sf"], policy, env["project"].id)
    run_id = await new_run(env)
    await set_input(env, run_id, {"feature": "x", "target_id": str(target_id)})
    return run_id, target_id


async def change(env, model, row_id, **values):  # noqa: F811
    async with env["sf"]() as s:
        await s.execute(update(model).where(model.id == row_id).values(**values))
        await s.commit()


async def start(env, run_id, engine, gateway=None, **kw):  # noqa: F811
    gateway = gateway or FakeGateway(always(READ))
    return await go(env, run_id, engine, gateway, target_store=DatabaseTargetStore(), **kw)


@contextmanager
def everything_published() -> Iterator[List[str]]:
    seen: List[str] = []

    async def record(payload: Any, *args: Any, **kwargs: Any) -> None:
        seen.append(payload.model_dump_json())

    with patch("qa_agentos.runtime.pubsub.publish_run_event", record):
        yield seen


async def whole_database(env) -> str:  # noqa: F811
    """Every row of every table, checkpoints included (binary columns appear as hex)."""
    parts = []
    async with env["sf"]() as s:
        tables = (await s.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"))).scalars()
        for table in tables.all():
            parts += (await s.execute(text(f'SELECT row_to_json(t)::text FROM "{table}" t'))).scalars().all()
    return "\n".join(parts)


@pytest.mark.parametrize("outcome", ["echoes", "crashes", "crashes_after_changes"])
async def test_password_reaches_the_engine_and_nothing_else(env, no_dispatch, outcome):  # noqa: F811
    writes = outcome == "crashes_after_changes"
    pair = base64.b64encode(f"tester:{PASSWORD}".encode()).decode()

    async def work(request: ExecutionRequest) -> ExecutionResult:
        [credential] = request.credentials
        assert credential.values["password"].get_secret_value() == PASSWORD
        assert timedelta(0) < credential.expires_at - utc_now() <= timedelta(seconds=330)
        if outcome != "echoes":
            raise ConnectionError(f"cannot send {PASSWORD} ({pair}) to {request!r}")
        text_ = f"server said: {PASSWORD}, Basic {pair}"
        cases = (
            CaseResult(
                case_id=case_id, status=CaseStatus.FAILED, duration_ms=1,
                assertions=(AssertionResult(assertion_id="a1", passed=False, message=text_),),
                failure=CaseFailure(category=FailureCategory.ASSERTION, message=text_),
            )
            for case_id in request.plan.case_ids
        )
        return completed(request, *cases)

    engine = FakeEngine(work=work)
    gateway = FakeGateway(always(WRITE if writes else READ))
    run_id, _ = await targeted_run(env, MAY_WRITE if writes else READ_ONLY)
    with capture_logs() as logs, everything_published() as events:
        result: Any = None
        try:
            result = await start(env, run_id, engine, gateway)
            if writes:
                [approval] = await approvals(env, run_id)
                await decide(env, approval.id, "approved")
                result = await start(env, run_id, engine, gateway, wf="wf-2")
        except Exception as exc:
            assert outcome == "crashes"
            chain: Any = exc
            while chain is not None:
                assert "MARKED" not in str(chain)
                chain = chain.__cause__ or chain.__context__
    assert len(engine.requests) == 1
    assert (result is None) is (outcome == "crashes")
    database = await whole_database(env)
    assert str(run_id) in database and logs and events and gateway.calls
    if outcome == "echoes":
        assert PLACEHOLDER in json.dumps((await load(env, run_id))["run"].output_payload)
    for place in (database, str(logs), "\n".join(events), json.dumps(gateway.calls), str(result)):
        for form in ("MARKED", "MARKED".encode().hex(), pair, pair.encode().hex()):
            assert form not in place


async def test_run_cannot_use_another_projects_target(env):  # noqa: F811
    project_id, target_id = await stored_target(env["sf"])
    try:
        for given in (str(target_id), str(uuid.uuid4()), "x", None):
            run_id, engine = await new_run(env), FakeEngine()
            await set_input(env, run_id, {"feature": "x", **({"target_id": given} if given else {})})
            await start(env, run_id, engine)
            run = (await load(env, run_id))["run"]
            assert (run.status, run.error_code) == ("failed", "TARGET_UNAVAILABLE") and engine.requests == []
            assert "Shop" not in run.error_message
    finally:
        await drop_project(env["sf"], project_id)


async def test_private_target_is_refused_once_the_setting_is_off(env, monkeypatch):  # noqa: F811
    policy = READ_ONLY.model_copy(update={"allow_private_network": True})
    for allowed, status in ((True, "succeeded"), (False, "failed")):
        monkeypatch.setattr(settings, "ALLOW_PRIVATE_TARGETS", allowed)
        run_id, _ = await targeted_run(env, policy)
        assert (await start(env, run_id, FakeEngine()))["status"] == status


@pytest.mark.parametrize("problem", ["no_key", "wrong_key", "moved"])
async def test_unusable_credential_stops_the_run_before_the_tests(env, monkeypatch, problem):  # noqa: F811
    run_id, target_id = await targeted_run(env)
    if problem == "moved":
        _, other = await targeted_run(env)
        async with env["sf"]() as s:
            rows = {c.target_id: c for c in (await s.execute(select(TargetCredential))).scalars() if c.target_id in (target_id, other)}
        await change(env, TargetCredential, rows[target_id].id, encrypted_values=rows[other].encrypted_values)
    else:
        monkeypatch.setattr(settings, "TARGET_CREDENTIALS_KEY", None if problem == "no_key" else SecretStr(KEY_2))
    engine = FakeEngine()
    await start(env, run_id, engine)
    state = await load(env, run_id)
    assert (state["run"].status, state["run"].error_code) == ("failed", "CREDENTIALS_UNAVAILABLE")
    assert engine.requests == [] and "test_execution" not in [s.step_type for s in state["steps"]]


@pytest.mark.parametrize("values,status,error", [
    ({"is_active": False}, "failed", "TARGET_UNAVAILABLE"),
    ({"policy": READ_ONLY.model_dump(mode="json")}, "failed", "PLAN_NO_LONGER_ALLOWED"),
    ({"policy": MAY_WRITE.model_copy(update={"allowed_origins": ("https://new.example.com", *MAY_WRITE.allowed_origins)}).model_dump(mode="json")}, "waiting_for_approval", None),
    ({"name": "Renamed"}, "succeeded", None),
])
async def test_target_changed_while_waiting_for_approval(env, no_dispatch, values, status, error):  # noqa: F811
    engine, gateway = FakeEngine(), FakeGateway(always(WRITE))
    run_id, target_id = await targeted_run(env, MAY_WRITE)
    assert (await start(env, run_id, engine, gateway))["status"] == "waiting_for_approval"
    await change(env, TestTarget, target_id, **values)
    [approval] = await approvals(env, run_id)
    await decide(env, approval.id, "approved")
    await start(env, run_id, engine, gateway, wf="wf-2")
    run = (await load(env, run_id))["run"]
    assert (run.status, run.error_code) == (status, error)
    assert len(engine.requests) == (1 if status == "succeeded" else 0)
    assert len(await approvals(env, run_id)) == (2 if status == "waiting_for_approval" else 1)


@pytest.mark.parametrize("values,error", [
    ({"is_active": False}, "TARGET_UNAVAILABLE"),
    ({"policy": READ_ONLY.model_copy(update={"allowed_origins": ("https://new.example.com",)}).model_dump(mode="json")}, "TARGET_CHANGED"),
])
async def test_interrupted_tests_do_not_start_again_on_a_changed_target(env, values, error):  # noqa: F811
    async def work(request: ExecutionRequest) -> ExecutionResult:
        raise ConnectionError("lost")

    engine = FakeEngine(work=work)
    run_id, target_id = await targeted_run(env)
    with pytest.raises(Exception, match="ConnectionError"):
        await start(env, run_id, engine)
    await change(env, TestTarget, target_id, **values)
    await start(env, run_id, engine, attempt=2)
    state = await load(env, run_id)
    assert (state["run"].status, state["run"].error_code) == ("failed", error)
    assert len(engine.requests) == 1
    assert [s.status for s in state["steps"] if s.step_type == "test_execution"] == ["failed"]
