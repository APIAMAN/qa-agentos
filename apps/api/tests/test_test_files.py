"""Files of a test run: checked, freed from credentials, stored, and kept private if that is impossible."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any, Dict, Tuple
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from qa_agentos.execution_contracts import ArtifactReference, ArtifactType, CredentialKind, ExecutionRequest
from qa_agentos.models.domain import Artifact
from qa_agentos.modules.bugs.tools import make_log_parse
from qa_agentos.modules.reports.service import ReportsService
from qa_agentos.runtime.testruns import files as files_module
from qa_agentos.runtime.testruns.redaction import PLACEHOLDER, clean_text
from qa_agentos.runtime.tools.dispatcher import ToolExecutionContext
from qa_agentos.runtime.tools.errors import ToolInputInvalidError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_api_key_security import make_key, make_project
from test_m3_reliability import FakeGateway, _cleanup, always, env, load  # noqa: F401 (fixtures)
from test_report_export import FakeStorage
from test_targets import (  # noqa: F401 (key is a fixture)
    PASSWORD,
    drop_project,
    everything_published,
    key,
    secret_request,
    start,
    targeted_run,
    whole_database,
)
from test_test_run_graph import READ, FakeEngine, completed, quick_checks, report_of  # noqa: F401 (fixture)

PNG = b"\x89PNG\r\n" + PASSWORD.encode()


@pytest.fixture(autouse=True)
def storage():
    found = FakeStorage()
    with (
        patch("qa_agentos.runtime.testruns.files.get_storage_client", return_value=found),
        patch("qa_agentos.modules.artifacts.service.get_storage_client", return_value=found),
        patch("qa_agentos.modules.reports.service.get_storage_client", return_value=found),
        patch("qa_agentos.modules.bugs.tools.get_storage_client", return_value=found),
    ):
        yield found


def ref(name: str, kind: ArtifactType, data: bytes, content_type: str = "text/html", **more: Any) -> ArtifactReference:
    values: Dict[str, Any] = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "sensitive": False, **more}
    return ArtifactReference(name=name, artifact_type=kind, content_type=content_type, **values)


def engine_with(*items: Tuple[ArtifactReference, bytes]) -> FakeEngine:
    async def work(request: ExecutionRequest) -> Any:
        return completed(request).model_copy(update={"artifacts": tuple(r for r, _ in items)})

    engine = FakeEngine(work=work)
    engine.files = {r.name: data for r, data in items}
    return engine


async def artifacts_of(env, run_id) -> Dict[str, Artifact]:  # noqa: F811
    async with env["sf"]() as s:
        rows = (await s.execute(select(Artifact).where(Artifact.run_id == run_id, Artifact.artifact_type != "report"))).scalars()
        return {row.name: row for row in rows}


async def files_of(env, run_id) -> Dict[str, Any]:  # noqa: F811
    [step] = [s for s in (await load(env, run_id))["steps"] if s.step_type == "test_execution"]
    return step.output_data


async def test_passwords_are_removed_and_uncleanable_files_are_private(env, storage):  # noqa: F811
    log = f"sent {PASSWORD}\r\nok é\n".encode()
    wide = f"sent {PASSWORD}".encode("utf-16")
    items = (
        (ref("log", ArtifactType.LOG, log, case_id="TC-1"), log),
        (ref("body", ArtifactType.JSON, b'{"a": 1}'), b'{"a": 1}'),
        (ref("marked", ArtifactType.TEXT, b"cookie", sensitive=True), b"cookie"),
        (ref("wide", ArtifactType.TEXT, wide), wide),
        (ref("latin", ArtifactType.TEXT, b"caf\xe9"), b"caf\xe9"),
        (ref("shot", ArtifactType.SCREENSHOT, PNG, "image/png"), PNG),
        (ref("page", ArtifactType.SCREENSHOT, b"<script>", "image/svg+xml"), b"<script>"),
    )
    run_id, _ = await targeted_run(env)
    with everything_published() as events:
        await start(env, run_id, engine_with(*items))
    assert (await report_of(env, run_id)).verdict == "passed"

    rows = await artifacts_of(env, run_id)
    assert {name: (row.sensitive, row.content_type) for name, row in rows.items()} == {
        "log": (False, "text/plain"), "body": (False, "application/json"), "marked": (True, "text/plain"),
        "wide": (True, "application/octet-stream"), "latin": (True, "application/octet-stream"),
        "shot": (True, "image/png"), "page": (True, "application/octet-stream"),
    }  # fmt: skip
    cleaned = f"sent {PLACEHOLDER}\r\nok é\n".encode()
    assert storage.objects[rows["log"].minio_key] == (cleaned, "text/plain")
    assert storage.objects[rows["shot"].minio_key][0] == PNG
    assert (rows["log"].content_hash, rows["log"].file_size_bytes) == (hashlib.sha256(cleaned).hexdigest(), len(cleaned))

    saved = await files_of(env, run_id)
    assert saved["files"]["problems"] == [] and len(saved["files"]["stored"]) == 7
    assert saved["files"]["stored"][0] == {"artifact_id": str(rows["log"].id), "name": "log", "case_id": "TC-1", "sensitive": False}
    assert [a["sensitive"] for a in saved["result"]["artifacts"]] == [False, False, True, True, True, True, True]
    everything = await whole_database(env) + "\n".join(events)
    # The checksum of the original would allow guessing the password offline.
    assert "MARKED" not in everything and hashlib.sha256(log).hexdigest() not in everything
    assert sum('"event":"artifact.created"' in e for e in events) == 7


async def test_damaged_and_missing_files_do_not_change_the_results(env, storage):  # noqa: F811
    good = ref("good", ArtifactType.TEXT, b"good")
    engine = engine_with(
        (good, b"good"),
        (ref("changed", ArtifactType.TEXT, b"abc"), b"abd"),
        (ref("longer", ArtifactType.TEXT, b"abc", size_bytes=2), b"abc"),
    )
    lost = ref("lost", ArtifactType.TEXT, b"x")
    engine.files["unannounced"] = b"?"
    work = engine.work

    async def and_lost(request: ExecutionRequest) -> Any:
        result = await work(request)
        return result.model_copy(update={"artifacts": (*result.artifacts, lost)})

    engine.work = and_lost
    run_id, _ = await targeted_run(env)
    await start(env, run_id, engine)
    assert (await report_of(env, run_id)).verdict == "passed"
    assert set(await artifacts_of(env, run_id)) == {"good"} and storage.uploads == ["good"]
    mismatch = "does not match its size or checksum"
    assert (await files_of(env, run_id))["files"]["problems"] == [
        {"name": "changed", "reason": mismatch}, {"name": "longer", "reason": mismatch}, {"name": "lost", "reason": "not received"},
    ]  # fmt: skip


@pytest.mark.parametrize("problem", ["down", "slow", "bug"])
async def test_results_survive_a_storage_failure(env, storage, monkeypatch, problem):  # noqa: F811
    if problem == "down":
        storage.fail = True
    elif problem == "slow":
        monkeypatch.setattr("qa_agentos.runtime.testruns.graph.STORE_SECONDS", 0.0)
    else:
        monkeypatch.setattr(files_module, "_clean", lambda *_: 1 / 0)
    run_id, _ = await targeted_run(env)
    await start(env, run_id, engine_with(*((ref(n, ArtifactType.TEXT, b"x"), b"x") for n in ("a", "b"))))
    assert (await report_of(env, run_id)).verdict == "passed"
    saved = await files_of(env, run_id)
    assert saved["files"] == {"stored": [], "problems": [{"name": n, "reason": "could not be stored"} for n in ("a", "b")]}
    assert saved["result"]["artifacts"] == [] and storage.objects == {}


@pytest.mark.parametrize("when", ["during", "after"])
async def test_files_of_a_cancelled_run_are_deleted(env, storage, quick_checks, monkeypatch, when):  # noqa: F811
    run_id, _ = await targeted_run(env)
    upload, loop = storage.upload_artifact_bytes, asyncio.get_running_loop()

    async def cancel() -> None:
        from qa_agentos.models.domain import Run
        from sqlalchemy import update

        async with env["sf"]() as s:
            await s.execute(update(Run).where(Run.id == run_id).values(status="cancelled"))
            await s.commit()

    def slow(**kw: Any) -> Any:
        import time

        asyncio.run_coroutine_threadsafe(cancel(), loop).result(10)
        time.sleep(1.0 if when == "during" else 0)
        return upload(**kw)

    monkeypatch.setattr(storage, "upload_artifact_bytes", slow)
    await start(env, run_id, engine_with((ref("a", ArtifactType.TEXT, b"x"), b"x")))
    assert storage.uploads == ["a"] and storage.objects == {}
    assert await artifacts_of(env, run_id) == {}


async def test_sensitive_files_are_in_no_report_and_reach_no_model(env, storage):  # noqa: F811
    items = ((ref("open", ArtifactType.LOG, b"OPEN-TEXT"), b"OPEN-TEXT"), (ref("private", ArtifactType.LOG, b"PRIVATE-TEXT", sensitive=True), b"PRIVATE-TEXT"))
    run_id, _ = await targeted_run(env)
    await start(env, run_id, engine_with(*items))
    async with env["sf"]() as s:
        report = await ReportsService.build_run_report(s, run_id, env["project"].id)
        assert [a["name"] for a in report["artifacts"]] == ["open"]
        await ReportsService.export_run_report(s, run_id, env["project"].id)
    exported = [data.decode() for name, (data, _) in storage.objects.items() if "report-" in name]
    assert len(exported) == 2 and "OPEN-TEXT" in exported[1]
    rows = await artifacts_of(env, run_id)
    for text in exported:
        assert "PRIVATE-TEXT" not in text and str(rows["private"].id) not in text

    parse = make_log_parse(env["sf"])
    context = ToolExecutionContext(run_id=run_id, project_id=env["project"].id, step_number=1, agent_version=None)
    assert await parse({"artifact_id": str(rows["open"].id)}, context)
    with pytest.raises(ToolInputInvalidError, match="sensitive"):
        await parse({"artifact_id": str(rows["private"].id)}, context)


async def test_sensitive_files_have_no_open_link(client: AsyncClient, db_session: AsyncSession, storage):
    project = await make_project(db_session)
    headers = await make_key(db_session, project, ["artifacts:read"])
    for name, sensitive in (("open", False), ("private", True)):
        storage.objects[name] = (b"data", "text/html")
        db_session.add(
            Artifact(
                id=uuid.uuid4(), project_id=project.id, name=name, artifact_type="text", minio_key=name, content_hash="0" * 64,
                file_size_bytes=4, sensitive=sensitive, content_type="text/plain" if sensitive else None,
            )
        )  # fmt: skip
    await db_session.commit()
    items = {i["name"]: i for i in (await client.get("/v1/artifacts", headers=headers)).json()["items"]}
    assert items["open"]["download_url"] and not items["open"]["sensitive"]
    assert items["private"]["download_url"] is None and items["private"]["sensitive"]
    one = (await client.get(f"/v1/artifacts/{items['private']['id']}", headers=headers)).json()
    assert one["download_url"] is None and one["sensitive"]
    private = await client.get(f"/v1/artifacts/{items['private']['id']}/download", headers=headers)
    assert private.content == b"data" and private.headers["cache-control"] == "no-store"
    assert private.headers["content-type"].startswith("text/plain") and private.headers["x-content-type-options"] == "nosniff"
    assert (await client.get(f"/v1/artifacts/{items['private']['id']}/download")).status_code == 401


def test_cleaning_text_files():
    request = secret_request()
    text = json.dumps({"password": PASSWORD}) + "\n" * 5000
    cleaned = clean_text(text, request.credentials)
    assert cleaned is not None and json.loads(cleaned) == {"password": PLACEHOLDER} and len(cleaned) > 5000
    assert clean_text("nothing here", ()) == "nothing here"
    short = secret_request(CredentialKind.BEARER, token="a")
    assert clean_text("a" * 1000, short.credentials, 20_000) is None
    assert clean_text("a" * 10, short.credentials, 20_000) == PLACEHOLDER * 10
