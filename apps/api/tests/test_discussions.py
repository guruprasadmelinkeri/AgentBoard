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
from app.domains.activity.models import ActivityEvent
from app.domains.discussions import routes as discussion_routes
from app.domains.discussions.models import Decision, DiscussionMessage, DiscussionThread
from app.domains.identity.models import (
    Project,
    ProjectMembership,
    Team,
    TeamMembership,
    User,
    UserSession,
)
from app.main import app


@pytest.mark.asyncio
async def test_discussion_decisions_authorization_and_activity_are_transactional(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    token = secrets.token_urlsafe(32)
    denied_token = secrets.token_urlsafe(32)

    async with factory() as session:
        user = User(issuer="https://id.example", subject="discussion-member")
        denied = User(issuer="https://id.example", subject="discussion-outsider")
        team = Team(name="Discussion team")
        session.add_all([user, denied, team])
        await session.flush()
        project = Project(name="Project", team_id=team.id)
        other_project = Project(name="Other project", team_id=team.id)
        session.add_all([project, other_project])
        await session.flush()
        session.add_all(
            [
                TeamMembership(user_id=user.id, team_id=team.id),
                ProjectMembership(user_id=user.id, project_id=project.id),
                ProjectMembership(user_id=user.id, project_id=other_project.id),
                UserSession(
                    token_hash=hashlib.sha256(token.encode()).hexdigest(),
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
        project_id, other_project_id = project.id, other_project.id
        await session.commit()

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    headers = {"Origin": "http://localhost:3000"}
    try:
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("agentboard_session", token)
            created_thread = await client.post(
                f"/api/v1/projects/{project_id}/threads",
                json={"title": "Design discussion"},
                headers=headers,
            )
            assert created_thread.status_code == 201
            thread_id = created_thread.json()["id"]
            created_thread_two = await client.post(
                f"/api/v1/projects/{project_id}/threads",
                json={"title": "Follow-up discussion"},
                headers=headers,
            )
            assert created_thread_two.status_code == 201
            thread_page = await client.get(f"/api/v1/projects/{project_id}/threads?limit=1")
            assert thread_page.json()["hasMore"] is True
            assert thread_page.json()["nextOffset"] == 1
            older_threads = await client.get(
                f"/api/v1/projects/{project_id}/threads?limit=1&offset=1"
            )
            assert len(older_threads.json()["items"]) == 1
            assert {
                thread_page.json()["items"][0]["id"],
                older_threads.json()["items"][0]["id"],
            } == {thread_id, created_thread_two.json()["id"]}

            created_message = await client.post(
                f"/api/v1/threads/{thread_id}/messages",
                json={"body": "Use a modular monolith."},
                headers=headers,
            )
            assert created_message.status_code == 201
            second_message = await client.post(
                f"/api/v1/threads/{thread_id}/messages",
                json={"body": "Use the existing repository."},
                headers=headers,
            )
            assert second_message.status_code == 201
            listed_messages = await client.get(f"/api/v1/threads/{thread_id}/messages?limit=1")
            assert listed_messages.json()["hasMore"] is True
            older_messages = await client.get(
                f"/api/v1/threads/{thread_id}/messages?limit=1&offset=1"
            )
            assert {
                listed_messages.json()["items"][0]["body"],
                older_messages.json()["items"][0]["body"],
            } == {"Use a modular monolith.", "Use the existing repository."}

            first = await client.post(
                f"/api/v1/projects/{project_id}/decisions",
                json={"title": "Backend", "decision": "Use FastAPI"},
                headers=headers,
            )
            assert first.status_code == 201
            replacement = await client.post(
                f"/api/v1/projects/{project_id}/decisions",
                json={
                    "title": "Backend update",
                    "decision": "Keep the modular monolith",
                    "supersedesId": first.json()["id"],
                },
                headers=headers,
            )
            assert replacement.status_code == 201
            assert replacement.json()["supersedesId"] == first.json()["id"]
            decisions_page = await client.get(f"/api/v1/projects/{project_id}/decisions?limit=1")
            assert decisions_page.json()["hasMore"] is True
            assert decisions_page.json()["nextOffset"] == 1
            recorded_events = await client.get(f"/api/v1/activity?projectId={project_id}")
            decision_event = next(
                item
                for item in recorded_events.json()["items"]
                if item["eventType"] == "decision.recorded"
                and item["payload"]["decisionId"] == replacement.json()["id"]
            )
            assert decision_event["payload"]["supersedesId"] == first.json()["id"]
            thread_event = next(
                item
                for item in recorded_events.json()["items"]
                if item["eventType"] == "discussion.thread_created"
                and item["payload"]["threadId"] == created_thread_two.json()["id"]
            )
            assert thread_event["payload"]["title"] == "Follow-up discussion"
            cross_project = await client.post(
                f"/api/v1/projects/{other_project_id}/decisions",
                json={
                    "title": "Wrong scope",
                    "decision": "Do not link",
                    "supersedesId": first.json()["id"],
                },
                headers=headers,
            )
            assert cross_project.status_code == 422

            async with httpx2.AsyncClient(transport=transport, base_url="http://test") as outsider:
                outsider.cookies.set("agentboard_session", denied_token)
                denied_messages = await outsider.get(f"/api/v1/threads/{thread_id}/messages")
                assert denied_messages.status_code == 403
                denied_threads = await outsider.get(f"/api/v1/projects/{project_id}/threads")
                assert denied_threads.status_code == 403

            async def fail_append(*args, **kwargs):
                raise RuntimeError("activity append failed")

            monkeypatch.setattr(discussion_routes, "append_event", fail_append)
            failed_thread = await client.post(
                f"/api/v1/projects/{project_id}/threads",
                json={"title": "This must roll back."},
                headers=headers,
            )
            assert failed_thread.status_code == 500
            failed_message = await client.post(
                f"/api/v1/threads/{thread_id}/messages",
                json={"body": "This must roll back."},
                headers=headers,
            )
            assert failed_message.status_code == 500

        async with factory() as session:
            messages = list(
                await session.scalars(
                    select(DiscussionMessage).where(DiscussionMessage.thread_id == UUID(thread_id))
                )
            )
            decisions = list(
                await session.scalars(select(Decision).where(Decision.project_id == project_id))
            )
            events = list(
                await session.scalars(
                    select(ActivityEvent).where(ActivityEvent.project_id == project_id)
                )
            )
            assert len(messages) == 2
            assert len(decisions) == 2
            threads = list(await session.scalars(select(DiscussionThread)))
            assert len(threads) == 2
            assert sum(event.event_type == "discussion.thread_created" for event in events) == 2
            assert sum(event.event_type == "discussion.message" for event in events) == 2
            assert sum(event.event_type == "decision.recorded" for event in events) == 2
    finally:
        app.dependency_overrides.pop(get_session, None)
        await engine.dispose()
