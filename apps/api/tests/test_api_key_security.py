"""API keys must not be able to extend their own reach, and must stop working when they expire."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest
from httpx import AsyncClient
from qa_agentos.core.security import create_access_token, hash_api_key
from qa_agentos.models.domain import APIKey, Project, User
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def make_project(db: AsyncSession) -> Project:
    project = Project(name="P", slug=f"p-{uuid.uuid4().hex[:8]}")
    db.add(project)
    await db.commit()
    return project


async def make_key(
    db: AsyncSession, project: Project, scopes: List[str], expires_at: Optional[datetime] = None
) -> Dict[str, str]:
    raw = f"qakey_{uuid.uuid4().hex}"
    db.add(
        APIKey(
            project_id=project.id, name="k", key_prefix=raw[6:14], hashed_key=hash_api_key(raw), scopes=scopes,
            expires_at=expires_at,
        )
    )
    await db.commit()
    return {"X-API-Key": raw}


async def make_user(db: AsyncSession) -> Dict[str, str]:
    user = User(email=f"{uuid.uuid4().hex[:8]}@example.com", hashed_password="x", role="owner")
    db.add(user)
    await db.commit()
    return {"Authorization": f"Bearer {create_access_token(subject=str(user.id))}"}


async def count(db: AsyncSession, model: Any) -> int:
    return int((await db.execute(select(func.count()).select_from(model))).scalar_one())


@pytest.mark.parametrize("scopes", [[], ["runs:read"], ["projects:read"], ["*"]])
async def test_api_key_cannot_create_keys_or_projects(client: AsyncClient, db_session: AsyncSession, scopes: List[str]):
    own, other = await make_project(db_session), await make_project(db_session)
    headers = await make_key(db_session, own, scopes)
    requests = [
        (f"/v1/projects/{own.id}/keys", {"name": "more", "scopes": ["*"]}),
        (f"/v1/projects/{other.id}/keys", {"name": "elsewhere", "scopes": ["*"]}),
        (f"/v1/projects/{uuid.uuid4()}/keys", {"name": "missing"}),  # same answer: reveals no project ids
        ("/v1/projects", {"name": "New", "slug": "new"}),
    ]
    for path, body in requests:
        response = await client.post(path, json=body, headers=headers)
        assert response.status_code == 403 and response.json()["error"]["code"] == "FORBIDDEN", path
        assert "raw_key" not in response.text
    assert (await count(db_session, APIKey), await count(db_session, Project)) == (1, 2)


async def test_creating_keys_and_projects_needs_a_login(client: AsyncClient, db_session: AsyncSession):
    project = await make_project(db_session)
    assert (await client.post(f"/v1/projects/{project.id}/keys", json={"name": "k"})).status_code == 401
    assert (await client.post("/v1/projects", json={"name": "N", "slug": "n"})).status_code == 401


async def test_signed_in_user_can_still_create_projects_and_keys(client: AsyncClient, db_session: AsyncSession):
    user = await make_user(db_session)
    project = await client.post("/v1/projects", json={"name": "N", "slug": "n"}, headers=user)
    assert project.status_code == 201
    key = await client.post(
        f"/v1/projects/{project.json()['id']}/keys", json={"name": "k", "scopes": ["projects:read"]}, headers=user
    )
    assert key.status_code == 201
    listed = await client.get("/v1/projects", headers={"X-API-Key": key.json()["raw_key"]})
    assert [p["id"] for p in listed.json()] == [project.json()["id"]]


@pytest.mark.parametrize("age,status", [(timedelta(seconds=1), 401), (timedelta(days=400), 401), (timedelta(hours=-1), 200), (None, 200)])
async def test_expired_key_is_refused(
    client: AsyncClient, db_session: AsyncSession, age: Optional[timedelta], status: int
):
    expires_at = None if age is None else datetime.now(timezone.utc) - age
    headers = await make_key(db_session, await make_project(db_session), ["*"], expires_at)
    for path in ("/v1/projects", "/v1/runs", "/v1/approvals"):
        response = await client.get(path, headers=headers)
        assert response.status_code == status, path
        if status == 401:
            assert response.json()["error"]["message"] == "API key has expired"


@pytest.mark.parametrize("scopes,status", [([], 403), (["runs:create"], 403), (["runs:read"], 404), (["*"], 404)])
async def test_live_run_events_need_the_read_scope(
    client: AsyncClient, db_session: AsyncSession, scopes: List[str], status: int
):
    """An allowed key gets past the check and learns that this run does not exist."""
    headers = await make_key(db_session, await make_project(db_session), scopes)
    response = await client.get(f"/v1/runs/{uuid.uuid4()}/events", headers=headers)
    assert response.status_code == status


@pytest.mark.parametrize("age,status", [(timedelta(minutes=5), 401), (timedelta(minutes=-5), 200)])
async def test_expiry_on_postgresql(pg_session: AsyncSession, age: timedelta, status: int):
    """PostgreSQL returns timestamps with a time zone, SQLite without."""
    from qa_agentos.core.errors import UnauthorizedError
    from qa_agentos.modules.auth.service import get_current_identity

    headers = await make_key(pg_session, await make_project(pg_session), ["*"], datetime.now(timezone.utc) - age)
    pg_session.expire_all()
    call = get_current_identity(bearer_token=None, x_api_key=headers["X-API-Key"], db=pg_session)
    if status == 200:
        assert (await call).is_api_key
    else:
        with pytest.raises(UnauthorizedError, match="expired"):
            await call
