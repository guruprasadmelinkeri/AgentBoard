import asyncio
import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.db.session import get_session
from app.domains.activity import routes as activity_routes
from app.domains.activity.models import ActivityEvent
from app.domains.activity.service import EventConflict, append_event
from app.domains.identity.models import (
    Project,
    ProjectMembership,
    Team,
    TeamMembership,
    User,
    UserSession,
)
from app.main import app


def test_realtime_subscribe_replays_after_cursor_and_requires_membership(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    async def seed():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        raw_token = secrets.token_urlsafe(32)
        denied_token = secrets.token_urlsafe(32)
        async with factory() as session:
            user = User(issuer="https://id.example", subject="socket-user")
            denied = User(issuer="https://id.example", subject="socket-denied")
            team = Team(name="Socket team")
            session.add_all([user, denied, team])
            await session.flush()
            project = Project(name="Socket project", team_id=team.id)
            session.add(project)
            await session.flush()
            session.add_all(
                [
                    TeamMembership(user_id=user.id, team_id=team.id),
                    ProjectMembership(user_id=user.id, project_id=project.id),
                    UserSession(
                        token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
                        user_id=user.id,
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    ),
                    UserSession(
                        token_hash=hashlib.sha256(denied_token.encode()).hexdigest(),
                        user_id=denied.id,
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    ),
                ]
            )
            event = await append_event(
                session,
                event_id=uuid4(),
                project_id=project.id,
                event_type="agent.progress",
                actor_id=user.id,
                payload={"summary": "replayed"},
            )
            project_id, sequence = project.id, event.sequence
            await session.commit()
        return factory, raw_token, denied_token, project_id, sequence

    factory, raw_token, denied_token, project_id, sequence = asyncio.run(seed())
    monkeypatch.setattr(activity_routes, "get_session_factory", lambda: factory)
    cursor = base64.urlsafe_b64encode(f"{project_id}:{sequence - 1}".encode()).decode().rstrip("=")
    try:
        with TestClient(app) as client:
            with client.websocket_connect(
                "/api/v1/realtime",
                cookies={"agentboard_session": raw_token},
                headers={"origin": "http://localhost:3000"},
            ) as ws:
                ws.send_json({"type": "subscribe", "projectId": str(project_id), "after": cursor})
                assert ws.receive_json()["type"] == "subscribed"
                message = ws.receive_json()
                assert message["eventType"] == "agent.progress"
                assert message["cursor"] == base64.urlsafe_b64encode(
                    f"{project_id}:{sequence}".encode()
                ).decode().rstrip("=")
            with client.websocket_connect(
                "/api/v1/realtime",
                cookies={"agentboard_session": denied_token},
                headers={"origin": "http://localhost:3000"},
            ) as ws:
                ws.send_json({"type": "subscribe", "projectId": str(project_id)})
                assert ws.receive_json() == {"type": "error", "code": "forbidden_project"}
    finally:
        asyncio.run(engine.dispose())


def test_realtime_rejects_untrusted_origin_before_authentication() -> None:
    class FakeWebSocket:
        headers = {"origin": "https://untrusted.example"}
        close_code: int | None = None

        async def close(self, code: int) -> None:
            self.close_code = code

    websocket = FakeWebSocket()
    asyncio.run(activity_routes.project_realtime(websocket))
    assert websocket.close_code == 4403


@pytest.mark.asyncio
async def test_activity_append_is_idempotent_ordered_and_caller_transactional() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(issuer="https://id.example", subject="activity-user")
        team = Team(name="Team")
        session.add_all([user, team])
        await session.flush()
        project = Project(name="Project", team_id=team.id)
        session.add(project)
        await session.flush()
        project_id = project.id
        event_id = uuid4()
        first = await append_event(
            session,
            event_id=event_id,
            project_id=project_id,
            event_type="agent.progress",
            actor_id=user.id,
            payload={"summary": "started"},
        )
        assert first.sequence == 1
        await session.rollback()
        assert await session.get(ActivityEvent, event_id) is None
        assert await session.get(Project, project_id) is None

    async with factory() as session:
        user = User(issuer="https://id.example", subject="activity-user")
        team = Team(name="Team")
        session.add_all([user, team])
        await session.flush()
        project = Project(name="Project", team_id=team.id)
        session.add(project)
        await session.flush()
        project_id = project.id
        first = await append_event(
            session,
            event_id=event_id,
            project_id=project_id,
            event_type="agent.progress",
            actor_id=user.id,
            payload={"summary": "started"},
        )
        duplicate = await append_event(
            session,
            event_id=event_id,
            project_id=project_id,
            event_type="agent.progress",
            actor_id=user.id,
            payload={"summary": "started"},
        )
        second = await append_event(
            session,
            event_id=uuid4(),
            project_id=project_id,
            event_type="agent.progress",
            actor_id=user.id,
            payload={"summary": "done"},
        )
        assert duplicate.sequence == first.sequence == 1
        assert second.sequence == 2
        with pytest.raises(EventConflict):
            await append_event(
                session,
                event_id=event_id,
                project_id=project_id,
                event_type="agent.progress",
                actor_id=user.id,
                payload={"summary": "different"},
            )
        await session.commit()
    await engine.dispose()


@pytest.mark.asyncio
async def test_activity_replay_is_project_authorized_and_cursor_scoped() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    raw_token = secrets.token_urlsafe(32)
    async with factory() as session:
        user = User(issuer="https://id.example", subject="member")
        denied = User(issuer="https://id.example", subject="non-member")
        team = Team(name="Team")
        session.add_all([user, denied, team])
        await session.flush()
        project = Project(name="Project", team_id=team.id)
        other_project = Project(name="Other", team_id=team.id)
        session.add_all([project, other_project])
        await session.flush()
        session.add_all(
            [
                TeamMembership(user_id=user.id, team_id=team.id),
                ProjectMembership(user_id=user.id, project_id=project.id),
                UserSession(
                    token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
                    user_id=user.id,
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
            ]
        )
        await append_event(
            session,
            event_id=uuid4(),
            project_id=project.id,
            event_type="discussion.message",
            actor_id=user.id,
            payload={"text": "hello"},
        )
        project_id, other_project_id = project.id, other_project.id
        await session.commit()

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("agentboard_session", raw_token)
            page = await client.get("/api/v1/activity", params={"projectId": str(project_id)})
            assert page.status_code == 200
            body = page.json()
            assert len(body["items"]) == 1
            assert body["items"][0]["cursor"] == body["nextCursor"]
            assert body["hasMore"] is False
            after = await client.get(
                "/api/v1/activity",
                params={"projectId": str(project_id), "after": body["nextCursor"]},
            )
            assert after.status_code == 200
            assert after.json()["items"] == []
            invalid = await client.get(
                "/api/v1/activity",
                params={"projectId": str(project_id), "after": "not-a-cursor"},
            )
            assert invalid.status_code == 400
            future = base64.urlsafe_b64encode(f"{project_id}:500".encode()).decode().rstrip("=")
            future_response = await client.get(
                "/api/v1/activity",
                params={"projectId": str(project_id), "after": future},
            )
            assert future_response.status_code == 400
            denied_response = await client.get(
                "/api/v1/activity", params={"projectId": str(other_project_id)}
            )
            assert denied_response.status_code == 403
    finally:
        app.dependency_overrides.pop(get_session, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_event_id_reuse_across_projects_is_conflict_without_sequence_gap() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        team = Team(name="Team")
        session.add(team)
        await session.flush()
        first_project = Project(name="First", team_id=team.id)
        second_project = Project(name="Second", team_id=team.id)
        session.add_all([first_project, second_project])
        await session.flush()
        event_id = uuid4()
        await append_event(
            session,
            event_id=event_id,
            project_id=first_project.id,
            event_type="agent.progress",
            payload={"summary": "started"},
        )
        await session.commit()

    async with factory() as session:
        second_project = await session.scalar(select(Project).where(Project.name == "Second"))
        with pytest.raises(EventConflict):
            await append_event(
                session,
                event_id=event_id,
                project_id=second_project.id,
                event_type="agent.progress",
                payload={"summary": "started"},
            )
        assert second_project.activity_sequence == 0
        await session.rollback()
    await engine.dispose()
