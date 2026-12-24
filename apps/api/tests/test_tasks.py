import hashlib
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.domains.activity.models import ActivityEvent
from app.domains.bridges.models import Bridge
from app.domains.identity.models import Project, ProjectMembership, Team, TeamMembership, User
from app.domains.tasks import routes
from app.domains.tasks.models import TaskApproval


@pytest.mark.asyncio
async def test_task_owner_approval_gate_and_revision_conflict():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(issuer="https://id.example", subject="task-lead")
        team = Team(name="Task team")
        session.add_all([user, team])
        await session.flush()
        project = Project(name="Task project", team_id=team.id)
        session.add(project)
        await session.flush()
        session.add_all(
            [
                TeamMembership(user_id=user.id, team_id=team.id, role="owner"),
                ProjectMembership(user_id=user.id, project_id=project.id, role="member"),
            ]
        )
        await session.flush()

        row = await routes.create_task(
            project.id,
            routes.TaskCreate(
                title="Build feature", goal="Implement it", acceptanceCriteria="It works"
            ),
            user,
            session,
        )
        assert row.status == "Draft" and row.revision == 1
        with pytest.raises(HTTPException) as missing_owner:
            await routes.transition_task(
                row.id,
                routes.TaskTransition(expectedRevision=1, status="AwaitingApproval"),
                user,
                session,
            )
        assert missing_owner.value.status_code == 422

        updated = await routes.update_task(
            row.id,
            routes.TaskUpdate(expectedRevision=1, ownerId=user.id),
            user,
            session,
        )
        assert updated.revision == 2 and updated.ownerId == user.id
        with pytest.raises(HTTPException) as stale:
            await routes.update_task(
                row.id, routes.TaskUpdate(expectedRevision=1, title="Stale"), user, session
            )
        assert stale.value.status_code == 409
        with pytest.raises(HTTPException) as blank_title:
            await routes.update_task(
                row.id, routes.TaskUpdate(expectedRevision=2, title="   "), user, session
            )
        assert blank_title.value.status_code == 422
        unchanged = await routes.get_task(row.id, user, session)
        assert unchanged.title == "Build feature" and unchanged.revision == 2
        combined = await routes.update_task(
            row.id,
            routes.TaskUpdate(expectedRevision=2, title="Updated feature", ownerId=None),
            user,
            session,
        )
        assert combined.title == "Updated feature" and combined.ownerId is None
        event_types = set(
            await session.scalars(
                select(ActivityEvent.event_type).where(ActivityEvent.task_id == row.id)
            )
        )
        assert {"task.assigned", "task.updated"} <= event_types
        reassigned = await routes.update_task(
            row.id, routes.TaskUpdate(expectedRevision=3, ownerId=user.id), user, session
        )
        assert reassigned.ownerId == user.id and reassigned.revision == 4
        ready = await routes.transition_task(
            row.id, routes.TaskTransition(expectedRevision=4, status="Ready"), user, session
        )
        assert ready.status == "Ready" and ready.revision == 5
        approved = await routes.transition_task(
            row.id,
            routes.TaskTransition(expectedRevision=5, status="AwaitingApproval"),
            user,
            session,
        )
        assert approved.status == "AwaitingApproval" and approved.revision == 6
        with pytest.raises(HTTPException) as execution:
            await routes.transition_task(
                row.id,
                routes.TaskTransition(expectedRevision=6, status="InProgress"),
                user,
                session,
            )
        assert execution.value.status_code == 409
    await engine.dispose()


@pytest.mark.asyncio
async def test_task_approval_is_owner_bridge_and_revision_bound():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        owner = User(issuer="https://id.example", subject="approval-owner")
        other = User(issuer="https://id.example", subject="approval-other")
        team = Team(name="Approval team")
        session.add_all([owner, other, team])
        await session.flush()
        project = Project(name="Approval project", team_id=team.id)
        session.add(project)
        await session.flush()
        session.add_all(
            [
                TeamMembership(user_id=owner.id, team_id=team.id, role="owner"),
                TeamMembership(user_id=other.id, team_id=team.id, role="member"),
                ProjectMembership(user_id=owner.id, project_id=project.id, role="member"),
                ProjectMembership(user_id=other.id, project_id=project.id, role="member"),
            ]
        )
        task = await routes.create_task(
            project.id,
            routes.TaskCreate(
                title="Approval task", goal="Start safely", acceptanceCriteria="Approval persists"
            ),
            owner,
            session,
        )
        task = await routes.update_task(
            task.id, routes.TaskUpdate(expectedRevision=1, ownerId=owner.id), owner, session
        )
        task = await routes.transition_task(
            task.id, routes.TaskTransition(expectedRevision=2, status="Ready"), owner, session
        )
        task = await routes.transition_task(
            task.id,
            routes.TaskTransition(expectedRevision=3, status="AwaitingApproval"),
            owner,
            session,
        )

        owner_secret = "owner-secret"
        other_secret = "other-secret"
        owner_bridge = Bridge(
            project_id=project.id,
            member_id=owner.id,
            name="Owner VS Code",
            credential_hash=hashlib.sha256(owner_secret.encode()).hexdigest(),
            protocol_version="1",
        )
        other_bridge = Bridge(
            project_id=project.id,
            member_id=other.id,
            name="Other VS Code",
            credential_hash=hashlib.sha256(other_secret.encode()).hexdigest(),
            protocol_version="1",
        )
        session.add_all([owner_bridge, other_bridge])
        await session.commit()

        with pytest.raises(HTTPException) as wrong_owner:
            await routes.approve_task_start(
                other_bridge.id,
                task.id,
                routes.TaskApprovalRequest(taskRevision=task.revision),
                session,
                f"Bearer {other_secret}",
            )
        assert wrong_owner.value.status_code == 403
        with pytest.raises(HTTPException) as stale:
            await routes.approve_task_start(
                owner_bridge.id,
                task.id,
                routes.TaskApprovalRequest(taskRevision=task.revision - 1),
                session,
                f"Bearer {owner_secret}",
            )
        assert stale.value.status_code == 409

        started = await routes.approve_task_start(
            owner_bridge.id,
            task.id,
            routes.TaskApprovalRequest(taskRevision=task.revision),
            session,
            f"Bearer {owner_secret}",
        )
        assert started.status == "InProgress" and started.revision == task.revision + 1
        approval = await session.scalar(select(TaskApproval).where(TaskApproval.task_id == task.id))
        assert approval is not None
        assert approval.task_revision == task.revision
        assert approval.approved_by == owner.id
        event_types = list(
            await session.scalars(
                select(ActivityEvent.event_type).where(ActivityEvent.task_id == task.id)
            )
        )
        assert "task.approval_recorded" in event_types

        with pytest.raises(HTTPException) as replay:
            await routes.approve_task_start(
                owner_bridge.id,
                task.id,
                routes.TaskApprovalRequest(taskRevision=task.revision),
                session,
                f"Bearer {owner_secret}",
            )
        assert replay.value.status_code == 409
        failed = await routes.report_execution_start_failure(
            owner_bridge.id,
            task.id,
            routes.TaskStartFailureRequest(
                taskRevision=started.revision,
                summary="Local Codex app-server failed before the turn started",
            ),
            session,
            f"Bearer {owner_secret}",
        )
        assert failed.status == "AwaitingApproval" and failed.revision == started.revision + 1
        owner_bridge.revoked_at = datetime.now(UTC)
        await session.commit()
        with pytest.raises(HTTPException) as revoked:
            await routes.approve_task_start(
                owner_bridge.id,
                task.id,
                routes.TaskApprovalRequest(taskRevision=task.revision),
                session,
                f"Bearer {owner_secret}",
            )
        assert revoked.value.status_code == 401
    await engine.dispose()
