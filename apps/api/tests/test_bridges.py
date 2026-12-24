from datetime import datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.domains.activity.models import ActivityEvent
from app.domains.bridges import routes
from app.domains.bridges.models import Bridge
from app.domains.discussions.models import Decision, DiscussionMessage, DiscussionThread
from app.domains.identity.models import Project, ProjectMembership, Team, TeamMembership, User
from app.domains.tasks.models import Task

discussion_tables = {
    Decision.__tablename__,
    DiscussionMessage.__tablename__,
    DiscussionThread.__tablename__,
}
assert discussion_tables <= Base.metadata.tables.keys()


@pytest.mark.asyncio
async def test_bridge_pairing_hashes_secret_and_ingests_events_idempotently():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        owner, team = User(issuer="https://id.example", subject="bridge-owner"), Team(name="Team")
        session.add_all([owner, team])
        await session.flush()
        project = Project(name="Bridge project", team_id=team.id)
        session.add(project)
        await session.flush()
        session.add_all(
            [
                ProjectMembership(project_id=project.id, user_id=owner.id),
                TeamMembership(team_id=team.id, user_id=owner.id),
            ]
        )
        await session.commit()

        paired = await routes.pair_bridge(
            project.id,
            routes.BridgePairRequest(name="Developer laptop", protocolVersion="1"),
            owner,
            session,
        )
        bridge = await session.get(Bridge, paired.id)
        assert paired.credential.startswith(f"ab_{paired.id.hex}.")
        assert bridge is not None and bridge.credential_hash != paired.credential
        auth = f"Bearer {paired.credential}"

        heartbeat = await routes.bridge_heartbeat(
            paired.id, routes.HeartbeatRequest(protocolVersion="1"), session, auth
        )
        assert heartbeat["status"] == "connected"
        assert isinstance(heartbeat["serverTime"], datetime)

        event_id = uuid4()
        body = routes.BridgeEventRequest(
            eventId=event_id,
            eventType="repository.change",
            payload={"paths": ["src/app.ts"], "summary": "Working tree changed"},
        )
        first = await routes.ingest_bridge_event(paired.id, body, session, auth)
        second = await routes.ingest_bridge_event(paired.id, body, session, auth)
        assert first.sequence == second.sequence
        assert first.duplicate is False
        assert second.duplicate is True
        event = await session.scalar(
            select(ActivityEvent).where(ActivityEvent.event_id == event_id)
        )
        assert event is not None and event.actor_id == owner.id
        assert event.event_type == "repository.change"

        with pytest.raises(HTTPException) as conflict:
            await routes.ingest_bridge_event(
                paired.id,
                body.model_copy(update={"payload": {"summary": "different"}}),
                session,
                auth,
            )
        assert conflict.value.status_code == 409
    await engine.dispose()


@pytest.mark.asyncio
async def test_bridge_rejects_wrong_owner_task_and_revoked_credentials():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        owner, other, team = (
            User(issuer="https://id.example", subject="bridge-owner"),
            User(issuer="https://id.example", subject="other"),
            Team(name="Team"),
        )
        session.add_all([owner, other, team])
        await session.flush()
        project = Project(name="Bridge project", team_id=team.id)
        session.add(project)
        await session.flush()
        session.add_all(
            [
                ProjectMembership(project_id=project.id, user_id=owner.id),
                ProjectMembership(project_id=project.id, user_id=other.id),
                TeamMembership(team_id=team.id, user_id=owner.id),
                TeamMembership(team_id=team.id, user_id=other.id),
            ]
        )
        task = Task(
            project_id=project.id,
            title="Task",
            goal="Goal",
            acceptance_criteria="Criteria",
            owner_id=other.id,
            status="InProgress",
            revision=2,
            created_by=other.id,
        )
        session.add(task)
        await session.commit()
        paired = await routes.pair_bridge(
            project.id,
            routes.BridgePairRequest(name="Owner device", protocolVersion="1"),
            owner,
            session,
        )
        auth = f"Bearer {paired.credential}"
        with pytest.raises(HTTPException) as wrong_owner:
            await routes.ingest_bridge_event(
                paired.id,
                routes.BridgeEventRequest(
                    eventId=uuid4(),
                    taskId=task.id,
                    eventType="agent.progress",
                    payload={"summary": "Not authorized"},
                ),
                session,
                auth,
            )
        assert wrong_owner.value.status_code == 403

        await routes.revoke_bridge(paired.id, owner, session)
        with pytest.raises(HTTPException) as revoked:
            await routes.bridge_task_offers(paired.id, session, auth)
        assert revoked.value.status_code == 401
    await engine.dispose()


@pytest.mark.asyncio
async def test_bridge_only_offers_owned_awaiting_approval_tasks():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        owner, other, team = (
            User(issuer="https://id.example", subject="offer-owner"),
            User(issuer="https://id.example", subject="offer-other"),
            Team(name="Team"),
        )
        session.add_all([owner, other, team])
        await session.flush()
        project = Project(name="Bridge project", team_id=team.id)
        session.add(project)
        await session.flush()
        running_task = Task(
            project_id=project.id,
            title="Current run",
            goal="Goal",
            acceptance_criteria="Criteria",
            owner_id=owner.id,
            status="InProgress",
            revision=5,
            created_by=owner.id,
        )
        session.add_all(
            [
                ProjectMembership(project_id=project.id, user_id=owner.id),
                ProjectMembership(project_id=project.id, user_id=other.id),
                TeamMembership(team_id=team.id, user_id=owner.id),
                TeamMembership(team_id=team.id, user_id=other.id),
                Task(
                    project_id=project.id,
                    title="Offer me",
                    goal="Goal",
                    acceptance_criteria="Criteria",
                    owner_id=owner.id,
                    status="AwaitingApproval",
                    revision=4,
                    created_by=owner.id,
                ),
                Task(
                    project_id=project.id,
                    title="Other member",
                    goal="Goal",
                    acceptance_criteria="Criteria",
                    owner_id=other.id,
                    status="AwaitingApproval",
                    revision=2,
                    created_by=other.id,
                ),
                running_task,
            ]
        )
        await session.commit()
        paired = await routes.pair_bridge(
            project.id,
            routes.BridgePairRequest(name="Owner device", protocolVersion="1"),
            owner,
            session,
        )
        offers = await routes.bridge_task_offers(paired.id, session, f"Bearer {paired.credential}")
        assert len(offers) == 1
        assert offers[0].title == "Offer me" and offers[0].revision == 4
        assert offers[0].ownerId == owner.id
        state = await routes.bridge_task_state(
            paired.id, running_task.id, session, f"Bearer {paired.credential}"
        )
        assert state.status == "InProgress" and state.revision == 5
        event_body = routes.BridgeEventRequest(
            eventId=uuid4(),
            taskId=running_task.id,
            eventType="agent.progress",
            payload={"summary": "Finished implementation"},
        )
        first_event = await routes.ingest_bridge_event(
            paired.id, event_body, session, f"Bearer {paired.credential}"
        )
        running_task.status = "Review"
        await session.commit()
        replayed_event = await routes.ingest_bridge_event(
            paired.id, event_body, session, f"Bearer {paired.credential}"
        )
        assert replayed_event.duplicate is True
        assert replayed_event.sequence == first_event.sequence
    await engine.dispose()
