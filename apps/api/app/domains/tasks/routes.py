from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.domains.activity.service import append_event
from app.domains.bridges.auth import bridge_for_credential
from app.domains.discussions.models import Decision, DiscussionMessage, DiscussionThread
from app.domains.identity.authorization import can_access_project
from app.domains.identity.models import Project, ProjectMembership, TeamMembership, User
from app.domains.identity.routes import CurrentUser
from app.domains.tasks.models import Task, TaskApproval, TaskDecisionContext, TaskThreadContext

router = APIRouter(tags=["tasks"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
STATUSES = {
    "Draft",
    "Ready",
    "AwaitingApproval",
    "InProgress",
    "NeedsInput",
    "Review",
    "Done",
    "Cancelled",
}
TRANSITIONS = {
    "Draft": {"Ready", "Cancelled"},
    "Ready": {"Draft", "AwaitingApproval", "Cancelled"},
    "AwaitingApproval": {"Ready", "Cancelled"},
    "InProgress": {"NeedsInput", "Review", "Cancelled"},
    "NeedsInput": {"Review", "Cancelled"},
    "Review": {"InProgress", "Done", "Cancelled"},
    "Done": set(),
    "Cancelled": set(),
}


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=10000)
    acceptanceCriteria: str = Field(min_length=1, max_length=10000)
    ownerId: UUID | None = None


class TaskUpdate(BaseModel):
    expectedRevision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    goal: str | None = Field(default=None, min_length=1, max_length=10000)
    acceptanceCriteria: str | None = Field(default=None, min_length=1, max_length=10000)
    ownerId: UUID | None = None


class TaskTransition(BaseModel):
    expectedRevision: int = Field(ge=1)
    status: str


class TaskContextUpdate(BaseModel):
    expectedRevision: int = Field(ge=1)
    decisionIds: list[UUID] = Field(default_factory=list, max_length=10)
    threadIds: list[UUID] = Field(default_factory=list, max_length=5)


class TaskApprovalRequest(BaseModel):
    taskRevision: int = Field(ge=1)


class TaskStartFailureRequest(BaseModel):
    taskRevision: int = Field(ge=1)
    summary: str = Field(min_length=1, max_length=2000)


class TaskOut(BaseModel):
    id: UUID
    projectId: UUID
    title: str
    goal: str
    acceptanceCriteria: str
    ownerId: UUID | None
    status: str
    revision: int
    createdBy: UUID
    createdAt: datetime
    updatedAt: datetime


class Page(BaseModel):
    items: list[TaskOut]
    nextOffset: int | None
    hasMore: bool


class ProjectMemberOut(BaseModel):
    id: UUID
    displayName: str
    email: str
    role: str


def out(row: Task) -> TaskOut:
    return TaskOut(
        id=row.id,
        projectId=row.project_id,
        title=row.title,
        goal=row.goal,
        acceptanceCriteria=row.acceptance_criteria,
        ownerId=row.owner_id,
        status=row.status,
        revision=row.revision,
        createdBy=row.created_by,
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


async def _task(
    session: AsyncSession, user: User, task_id: UUID, *, for_update: bool = False
) -> Task:
    query = select(Task).where(Task.id == task_id)
    if for_update:
        query = query.with_for_update()
    row = await session.scalar(query)
    if row is None:
        raise HTTPException(404, "Task not found")
    if not await can_access_project(session, user.id, row.project_id):
        raise HTTPException(403, "Project membership required")
    return row


async def _lead(session: AsyncSession, project_id: UUID, user_id: UUID) -> bool:
    project = await session.get(Project, project_id)
    if project is None:
        return False
    team_role = await session.scalar(
        select(TeamMembership.role).where(
            TeamMembership.team_id == project.team_id, TeamMembership.user_id == user_id
        )
    )
    project_role = await session.scalar(
        select(ProjectMembership.role).where(
            ProjectMembership.project_id == project_id, ProjectMembership.user_id == user_id
        )
    )
    return team_role in {"owner", "admin"} or project_role == "lead"


async def _owner_valid(session: AsyncSession, project_id: UUID, owner_id: UUID | None) -> bool:
    if owner_id is None:
        return True
    return bool(
        await session.scalar(
            select(ProjectMembership.id)
            .join(Project, Project.id == ProjectMembership.project_id)
            .join(TeamMembership, TeamMembership.team_id == Project.team_id)
            .where(
                ProjectMembership.project_id == project_id,
                ProjectMembership.user_id == owner_id,
                TeamMembership.user_id == owner_id,
            )
        )
    )


async def _event(session: AsyncSession, row: Task, kind: str, payload: dict):
    await append_event(
        session,
        event_id=uuid4(),
        project_id=row.project_id,
        task_id=row.id,
        actor_id=row.created_by,
        event_type=kind,
        payload=payload,
    )


@router.get("/projects/{projectId}/members", response_model=list[ProjectMemberOut])
async def project_members(projectId: UUID, user: CurrentUser, session: SessionDep):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(403, "Project membership required")
    rows = await session.execute(
        select(User, ProjectMembership.role)
        .join(ProjectMembership, ProjectMembership.user_id == User.id)
        .where(ProjectMembership.project_id == projectId)
        .order_by(User.display_name, User.id)
    )
    return [
        ProjectMemberOut(id=u.id, displayName=u.display_name, email=u.email, role=r)
        for u, r in rows
    ]


@router.get("/projects/{projectId}/tasks", response_model=Page)
async def list_tasks(
    projectId: UUID,
    user: CurrentUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(403, "Project membership required")
    rows = list(
        await session.scalars(
            select(Task)
            .where(Task.project_id == projectId)
            .order_by(Task.updated_at.desc(), Task.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
    )
    more = len(rows) > limit
    return {
        "items": [out(t) for t in rows[:limit]],
        "nextOffset": offset + limit if more else None,
        "hasMore": more,
    }


@router.post("/projects/{projectId}/tasks", response_model=TaskOut, status_code=201)
async def create_task(projectId: UUID, body: TaskCreate, user: CurrentUser, session: SessionDep):
    if not await can_access_project(session, user.id, projectId) or not await _lead(
        session, projectId, user.id
    ):
        raise HTTPException(403, "Project lead access required")
    if not await _owner_valid(session, projectId, body.ownerId):
        raise HTTPException(422, "Task owner must be a project member")
    row = Task(
        project_id=projectId,
        title=body.title.strip(),
        goal=body.goal.strip(),
        acceptance_criteria=body.acceptanceCriteria.strip(),
        owner_id=body.ownerId,
        created_by=user.id,
    )
    if not row.title or not row.goal or not row.acceptance_criteria:
        raise HTTPException(422, "Task fields cannot be blank")
    session.add(row)
    await session.flush()
    await append_event(
        session,
        event_id=uuid4(),
        project_id=projectId,
        task_id=row.id,
        actor_id=user.id,
        event_type="task.created",
        payload={"taskId": str(row.id), "title": row.title},
    )
    await session.commit()
    await session.refresh(row)
    return out(row)


@router.get("/tasks/{taskId}", response_model=TaskOut)
async def get_task(taskId: UUID, user: CurrentUser, session: SessionDep):
    return out(await _task(session, user, taskId))


@router.patch("/tasks/{taskId}", response_model=TaskOut)
async def update_task(taskId: UUID, body: TaskUpdate, user: CurrentUser, session: SessionDep):
    row = await _task(session, user, taskId, for_update=True)
    if not await _lead(session, row.project_id, user.id):
        raise HTTPException(403, "Project lead access required")
    if body.expectedRevision != row.revision:
        raise HTTPException(409, "Task revision is stale")
    fields = body.model_dump(exclude_unset=True, exclude={"expectedRevision"})
    if any(key != "ownerId" and value is None for key, value in fields.items()):
        raise HTTPException(422, "Task scope fields cannot be null")
    if "ownerId" in fields and not await _owner_valid(session, row.project_id, fields["ownerId"]):
        raise HTTPException(422, "Task owner must be a project member")
    changed_owner = "ownerId" in fields and fields["ownerId"] != row.owner_id
    scope_changed = any(key in fields for key in {"title", "goal", "acceptanceCriteria"})
    for key, value in fields.items():
        if isinstance(value, str):
            value = value.strip()
            if key in {"title", "goal", "acceptanceCriteria"} and not value:
                raise HTTPException(422, "Task fields cannot be blank")
        setattr(
            row,
            {"ownerId": "owner_id", "acceptanceCriteria": "acceptance_criteria"}.get(key, key),
            value,
        )
    if fields:
        row.revision += 1
    if changed_owner:
        await append_event(
            session,
            event_id=uuid4(),
            project_id=row.project_id,
            task_id=row.id,
            actor_id=user.id,
            event_type="task.assigned",
            payload={"taskId": str(row.id), "ownerId": str(row.owner_id) if row.owner_id else None},
        )
    if scope_changed:
        await append_event(
            session,
            event_id=uuid4(),
            project_id=row.project_id,
            task_id=row.id,
            actor_id=user.id,
            event_type="task.updated",
            payload={
                "taskId": str(row.id),
                "revision": row.revision,
                "title": row.title,
                "goal": row.goal,
                "acceptanceCriteria": row.acceptance_criteria,
            },
        )
    await session.commit()
    await session.refresh(row)
    return out(row)


@router.post("/tasks/{taskId}/transition", response_model=TaskOut)
async def transition_task(
    taskId: UUID, body: TaskTransition, user: CurrentUser, session: SessionDep
):
    row = await _task(session, user, taskId, for_update=True)
    if body.expectedRevision != row.revision:
        raise HTTPException(409, "Task revision is stale")
    if body.status == "AwaitingApproval" and row.owner_id is None:
        raise HTTPException(422, "Assign an individual owner before requesting approval")
    if body.status not in STATUSES or body.status not in TRANSITIONS[row.status]:
        raise HTTPException(409, "Invalid task status transition")
    if body.status == "InProgress":
        raise HTTPException(409, "Execution requires Module 9 approval")
    if not await _lead(session, row.project_id, user.id) and row.owner_id != user.id:
        raise HTTPException(403, "Task owner or project lead required")
    previous = row.status
    row.status = body.status
    row.revision += 1
    await append_event(
        session,
        event_id=uuid4(),
        project_id=row.project_id,
        task_id=row.id,
        actor_id=user.id,
        event_type="task.status_changed",
        payload={"taskId": str(row.id), "from": previous, "to": row.status},
    )
    await session.commit()
    await session.refresh(row)
    return out(row)


@router.post("/bridges/{bridgeId}/tasks/{taskId}/approval", response_model=TaskOut)
async def approve_task_start(
    bridgeId: UUID,
    taskId: UUID,
    body: TaskApprovalRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await bridge_for_credential(bridgeId, authorization, session)
    row = await session.scalar(select(Task).where(Task.id == taskId).with_for_update())
    if row is None:
        raise HTTPException(404, "Task not found")
    if row.project_id != bridge.project_id or row.owner_id != bridge.member_id:
        raise HTTPException(403, "Task is not assigned to this bridge owner and project")
    if row.status != "AwaitingApproval":
        raise HTTPException(409, "Task is not awaiting approval")
    if body.taskRevision != row.revision:
        raise HTTPException(409, "Task revision is stale")

    approval = TaskApproval(
        task_id=row.id,
        task_revision=row.revision,
        bridge_id=bridge.id,
        approved_by=bridge.member_id,
    )
    previous_status = row.status
    row.status = "InProgress"
    row.revision += 1
    session.add(approval)
    try:
        await session.flush()
        await append_event(
            session,
            event_id=uuid4(),
            project_id=row.project_id,
            task_id=row.id,
            actor_id=bridge.member_id,
            event_type="task.approval_recorded",
            payload={
                "taskId": str(row.id),
                "taskRevision": approval.task_revision,
                "bridgeId": str(bridge.id),
            },
        )
        await append_event(
            session,
            event_id=uuid4(),
            project_id=row.project_id,
            task_id=row.id,
            actor_id=bridge.member_id,
            event_type="task.status_changed",
            payload={
                "taskId": str(row.id),
                "from": previous_status,
                "to": row.status,
                "revision": row.revision,
            },
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Task revision was already approved") from exc
    await session.refresh(row)
    return out(row)


@router.post("/bridges/{bridgeId}/tasks/{taskId}/execution-start-failed", response_model=TaskOut)
async def report_execution_start_failure(
    bridgeId: UUID,
    taskId: UUID,
    body: TaskStartFailureRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await bridge_for_credential(bridgeId, authorization, session)
    row = await session.scalar(select(Task).where(Task.id == taskId).with_for_update())
    if row is None:
        raise HTTPException(404, "Task not found")
    if row.project_id != bridge.project_id or row.owner_id != bridge.member_id:
        raise HTTPException(403, "Task is not assigned to this bridge owner and project")
    if row.status != "InProgress" or row.revision != body.taskRevision:
        raise HTTPException(409, "Task revision is stale or no longer in progress")
    approval = await session.scalar(
        select(TaskApproval).where(
            TaskApproval.task_id == row.id,
            TaskApproval.task_revision == body.taskRevision - 1,
            TaskApproval.bridge_id == bridge.id,
        )
    )
    if approval is None:
        raise HTTPException(409, "No matching bridge approval exists for this task revision")

    row.status = "AwaitingApproval"
    row.revision += 1
    await append_event(
        session,
        event_id=uuid4(),
        project_id=row.project_id,
        task_id=row.id,
        actor_id=bridge.member_id,
        event_type="task.execution_start_failed",
        payload={"taskId": str(row.id), "summary": body.summary, "revision": row.revision},
    )
    await append_event(
        session,
        event_id=uuid4(),
        project_id=row.project_id,
        task_id=row.id,
        actor_id=bridge.member_id,
        event_type="task.status_changed",
        payload={"taskId": str(row.id), "from": "InProgress", "to": row.status},
    )
    await session.commit()
    await session.refresh(row)
    return out(row)


@router.put("/tasks/{taskId}/context", response_model=TaskOut)
async def replace_context(
    taskId: UUID, body: TaskContextUpdate, user: CurrentUser, session: SessionDep
):
    row = await _task(session, user, taskId, for_update=True)
    if not await _lead(session, row.project_id, user.id):
        raise HTTPException(403, "Project lead access required")
    if body.expectedRevision != row.revision:
        raise HTTPException(409, "Task revision is stale")
    if len(set(body.decisionIds)) != len(body.decisionIds) or len(set(body.threadIds)) != len(
        body.threadIds
    ):
        raise HTTPException(422, "Context references must not contain duplicates")
    decisions = (
        list(await session.scalars(select(Decision).where(Decision.id.in_(body.decisionIds))))
        if body.decisionIds
        else []
    )
    threads = (
        list(
            await session.scalars(
                select(DiscussionThread).where(DiscussionThread.id.in_(body.threadIds))
            )
        )
        if body.threadIds
        else []
    )
    if len(decisions) != len(set(body.decisionIds)) or any(
        d.project_id != row.project_id for d in decisions
    ):
        raise HTTPException(422, "Context decisions must belong to this project")
    if len(threads) != len(set(body.threadIds)) or any(
        t.project_id != row.project_id for t in threads
    ):
        raise HTTPException(422, "Context threads must belong to this project")
    await session.execute(delete(TaskDecisionContext).where(TaskDecisionContext.task_id == row.id))
    await session.execute(delete(TaskThreadContext).where(TaskThreadContext.task_id == row.id))
    session.add_all([TaskDecisionContext(task_id=row.id, decision_id=i) for i in body.decisionIds])
    session.add_all([TaskThreadContext(task_id=row.id, thread_id=i) for i in body.threadIds])
    row.revision += 1
    await append_event(
        session,
        event_id=uuid4(),
        project_id=row.project_id,
        task_id=row.id,
        actor_id=user.id,
        event_type="task.context_updated",
        payload={
            "decisionIds": [str(i) for i in body.decisionIds],
            "threadIds": [str(i) for i in body.threadIds],
        },
    )
    await session.commit()
    await session.refresh(row)
    return out(row)


@router.get("/tasks/{taskId}/context")
async def task_context(taskId: UUID, user: CurrentUser, session: SessionDep):
    row = await _task(session, user, taskId)
    decisions = await session.scalars(
        select(Decision)
        .join(TaskDecisionContext, TaskDecisionContext.decision_id == Decision.id)
        .where(TaskDecisionContext.task_id == row.id)
    )
    threads = await session.scalars(
        select(DiscussionThread)
        .join(TaskThreadContext, TaskThreadContext.thread_id == DiscussionThread.id)
        .where(TaskThreadContext.task_id == row.id)
    )
    result = []
    for thread in threads:
        messages = await session.scalars(
            select(DiscussionMessage)
            .where(DiscussionMessage.thread_id == thread.id)
            .order_by(DiscussionMessage.created_at.desc())
            .limit(5)
        )
        result.append(
            {
                "threadId": str(thread.id),
                "title": thread.title,
                "messages": [
                    {
                        "id": str(m.id),
                        "body": m.body[:2000],
                        "createdAt": m.created_at.isoformat(),
                    }
                    for m in reversed(list(messages))
                ],
            }
        )
    return {
        "task": out(row),
        "decisions": [
            {
                "id": str(d.id),
                "title": d.title,
                "decision": d.decision_text,
                "rationale": d.rationale,
            }
            for d in decisions
        ],
        "threads": result,
    }
