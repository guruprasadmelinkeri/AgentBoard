import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.db.session import get_session
from app.domains.identity import routes as identity_routes
from app.domains.identity.models import (
    Project,
    ProjectMembership,
    TeamMembership,
    User,
    UserSession,
)
from app.main import app


async def test_auth_routes_fail_closed_without_provider_or_session() -> None:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        login = await client.get("/api/v1/auth/login")
        current_user = await client.get("/api/v1/auth/me")

    assert login.status_code == 503
    assert current_user.status_code == 401


def test_identity_routes_are_registered_in_openapi() -> None:
    paths = app.openapi()["paths"]

    assert "/api/v1/auth/login" in paths
    assert "/api/v1/auth/callback" in paths
    assert "/api/v1/auth/me" in paths
    assert "/api/v1/teams" in paths


@pytest.mark.asyncio
async def test_team_invitation_is_single_use_and_creates_membership() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    owner_token = secrets.token_urlsafe(32)
    member_token = secrets.token_urlsafe(32)
    existing_token = secrets.token_urlsafe(32)
    async with factory() as session:
        owner = User(issuer="https://id.example", subject="owner", email="owner@example.test")
        member = User(issuer="https://id.example", subject="member", email="member@example.test")
        existing = User(
            issuer="https://id.example", subject="existing", email="existing@example.test"
        )
        session.add_all([owner, member, existing])
        await session.flush()
        session.add_all(
            [
                UserSession(
                    token_hash=hashlib.sha256(owner_token.encode()).hexdigest(),
                    user_id=owner.id,
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
                UserSession(
                    token_hash=hashlib.sha256(member_token.encode()).hexdigest(),
                    user_id=member.id,
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
                UserSession(
                    token_hash=hashlib.sha256(existing_token.encode()).hexdigest(),
                    user_id=existing.id,
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
            ]
        )
        await session.commit()

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    origin = {"Origin": "http://localhost:3000"}
    transport = httpx2.ASGITransport(app=app)
    try:
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as owner_client:
            owner_client.cookies.set("agentboard_session", owner_token)
            created = await owner_client.post(
                "/api/v1/teams", json={"name": "Shared team"}, headers=origin
            )
            assert created.status_code == 201
            team_id = created.json()["id"]
            invitation = await owner_client.post(
                f"/api/v1/teams/{team_id}/invitations", headers=origin
            )
            assert invitation.status_code == 201

        async with factory() as session:
            owner = await session.scalar(select(User).where(User.subject == "owner"))
            existing = await session.scalar(select(User).where(User.subject == "existing"))
            project = Project(name="Existing project", team_id=UUID(team_id))
            session.add(project)
            await session.flush()
            session.add_all(
                [
                    ProjectMembership(project_id=project.id, user_id=owner.id, role="lead"),
                    TeamMembership(team_id=UUID(team_id), user_id=existing.id, role="member"),
                ]
            )
            await session.commit()

        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as owner_client:
            owner_client.cookies.set("agentboard_session", owner_token)
            second_invitation = await owner_client.post(
                f"/api/v1/teams/{team_id}/invitations", headers=origin
            )
            assert second_invitation.status_code == 201

        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as member_client:
            member_client.cookies.set("agentboard_session", member_token)
            token = invitation.json()["token"]
            joined = await member_client.post(
                "/api/v1/team-invitations/accept", json={"token": token}, headers=origin
            )
            assert joined.status_code == 200
            assert joined.json()["role"] == "member"
            reused = await member_client.post(
                "/api/v1/team-invitations/accept", json={"token": token}, headers=origin
            )
            assert reused.status_code == 404
            member_cannot_invite = await member_client.post(
                f"/api/v1/teams/{team_id}/invitations", headers=origin
            )
            assert member_cannot_invite.status_code == 403
            listed = await member_client.get("/api/v1/teams")
            assert listed.status_code == 200
            assert listed.json()[0]["id"] == team_id
            projects = await member_client.get(f"/api/v1/teams/{team_id}/projects")
            assert projects.status_code == 200
            assert projects.json()[0]["name"] == "Existing project"
            cross_team = await member_client.get(f"/api/v1/teams/{UUID(int=0)}/projects")
            assert cross_team.status_code == 403

        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as existing_client:
            existing_client.cookies.set("agentboard_session", existing_token)
            rejoined = await existing_client.post(
                "/api/v1/team-invitations/accept",
                json={"token": second_invitation.json()["token"]},
                headers=origin,
            )
            assert rejoined.status_code == 200
            projects = await existing_client.get(f"/api/v1/teams/{team_id}/projects")
            assert projects.status_code == 200
            assert projects.json()[0]["name"] == "Existing project"
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_oidc_callback_creates_session_and_logout_revokes_it(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_session():
        async with factory() as session:
            yield session

    class FakeOidcClient:
        server_metadata = {"issuer": "https://id.example"}

        async def authorize_access_token(self, request):
            return {
                "userinfo": {
                    "iss": "https://id.example",
                    "sub": "oidc-user",
                    "email": "person@example.test",
                    "name": "Test Person",
                }
            }

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setattr(identity_routes, "_oidc_client", FakeOidcClient)
    transport = httpx2.ASGITransport(app=app)
    try:
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            callback = await client.get("/api/v1/auth/callback?code=fake&state=fake")
            assert callback.status_code == 303
            session_cookie = client.cookies.get("agentboard_session")
            assert session_cookie
            assert "httponly" in callback.headers["set-cookie"].lower()
            current_user = await client.get("/api/v1/auth/me")
            assert current_user.status_code == 200
            assert current_user.json()["displayName"] == "Test Person"
            logout = await client.post(
                "/api/v1/auth/logout", headers={"Origin": "http://localhost:3000"}
            )
            assert logout.status_code == 204
            assert (await client.get("/api/v1/auth/me")).status_code == 401
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
