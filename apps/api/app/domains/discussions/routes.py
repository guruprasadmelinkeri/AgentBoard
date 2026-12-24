from datetime import datetime
from typing import Annotated, Generic, TypeVar
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.domains.activity.service import append_event
from app.domains.discussions.models import Decision, DiscussionMessage, DiscussionThread
from app.domains.identity.authorization import can_access_project
from app.domains.identity.routes import CurrentUser
from app.domains.tasks.models import Task, TaskThreadContext

router = APIRouter(tags=["discussions and decisions"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class ThreadCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ThreadOut(BaseModel):
    id: UUID
    projectId: UUID
    title: str
    createdBy: UUID
    createdAt: datetime


class MessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=10000)


class MessageOut(BaseModel):
    id: UUID
    threadId: UUID
    authorId: UUID
    body: str
    createdAt: datetime


class DecisionCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    decision: str = Field(min_length=1, max_length=10000)
    rationale: str | None = Field(default=None, max_length=10000)
    supersedesId: UUID | None = None


class DecisionOut(BaseModel):
    id: UUID
    projectId: UUID
    title: str
    decision: str
    rationale: str | None
    authorId: UUID
    supersedesId: UUID | None
    createdAt: datetime


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    nextOffset: int | None
    hasMore: bool


def _page(rows: list, offset: int, limit: int, convert):
    has_more = len(rows) > limit
    visible = rows[:limit]
    return {
        "items": [convert(row) for row in visible],
        "nextOffset": offset + limit if has_more else None,
        "hasMore": has_more,
    }


def _thread_out(row: DiscussionThread) -> ThreadOut:
    return ThreadOut(
        id=row.id,
        projectId=row.project_id,
        title=row.title,
        createdBy=row.created_by,
        createdAt=row.created_at,
    )


def _message_out(row: DiscussionMessage) -> MessageOut:
    return MessageOut(
        id=row.id,
        threadId=row.thread_id,
        authorId=row.author_id,
        body=row.body,
        createdAt=row.created_at,
    )


def _decision_out(row: Decision) -> DecisionOut:
    return DecisionOut(
        id=row.id,
        projectId=row.project_id,
        title=row.title,
        decision=row.decision_text,
        rationale=row.rationale,
        authorId=row.author_id,
        supersedesId=row.supersedes_id,
        createdAt=row.created_at,
    )


@router.get("/projects/{projectId}/threads", response_model=Page[ThreadOut])
async def list_threads(
    projectId: UUID,
    user: CurrentUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(status_code=403, detail="Project membership required")
    rows = await session.scalars(
        select(DiscussionThread)
        .where(DiscussionThread.project_id == projectId)
        .order_by(DiscussionThread.created_at.desc(), DiscussionThread.id.desc())
        .offset(offset)
        .limit(limit + 1)
    )
    return _page(list(rows), offset, limit, _thread_out)


@router.post("/projects/{projectId}/threads", response_model=ThreadOut, status_code=201)
async def create_thread(
    projectId: UUID, body: ThreadCreate, user: CurrentUser, session: SessionDep
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(status_code=403, detail="Project membership required")
    row = DiscussionThread(project_id=projectId, title=body.title.strip(), created_by=user.id)
    if not row.title:
        raise HTTPException(status_code=422, detail="Thread title cannot be blank")
    session.add(row)
    await session.flush()
    await append_event(
        session,
        event_id=uuid4(),
        project_id=projectId,
        event_type="discussion.thread_created",
        actor_id=user.id,
        payload={"threadId": str(row.id), "title": row.title},
    )
    await session.commit()
    await session.refresh(row)
    return _thread_out(row)


@router.get("/tasks/{taskId}/threads", response_model=list[ThreadOut])
async def task_threads(taskId: UUID, user: CurrentUser, session: SessionDep):
    task = await session.get(Task, taskId)
    if task is None or not await can_access_project(session, user.id, task.project_id):
        raise HTTPException(404, "Task not found")
    rows = await session.scalars(
        select(DiscussionThread)
        .where(DiscussionThread.task_id == taskId)
        .order_by(DiscussionThread.created_at)
    )
    return [_thread_out(row) for row in rows]


@router.post("/tasks/{taskId}/threads", response_model=ThreadOut, status_code=201)
async def create_task_thread(
    taskId: UUID, body: ThreadCreate, user: CurrentUser, session: SessionDep
):
    task = await session.get(Task, taskId)
    if task is None or not await can_access_project(session, user.id, task.project_id):
        raise HTTPException(404, "Task not found")
    row = DiscussionThread(
        project_id=task.project_id, task_id=task.id, title=body.title.strip(), created_by=user.id
    )
    if not row.title:
        raise HTTPException(422, "Thread title cannot be blank")
    session.add(row)
    await session.flush()
    await append_event(
        session,
        event_id=uuid4(),
        project_id=task.project_id,
        task_id=task.id,
        actor_id=user.id,
        event_type="discussion.thread_created",
        payload={"threadId": str(row.id), "taskId": str(task.id), "title": row.title},
    )
    session.add(TaskThreadContext(task_id=task.id, thread_id=row.id))
    await session.commit()
    await session.refresh(row)
    return _thread_out(row)


async def _authorized_thread(
    session: AsyncSession, user_id: UUID, thread_id: UUID
) -> DiscussionThread:
    thread = await session.get(DiscussionThread, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if not await can_access_project(session, user_id, thread.project_id):
        raise HTTPException(status_code=403, detail="Project membership required")
    return thread


@router.get("/threads/{threadId}/messages", response_model=Page[MessageOut])
async def list_messages(
    threadId: UUID,
    user: CurrentUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    await _authorized_thread(session, user.id, threadId)
    rows = await session.scalars(
        select(DiscussionMessage)
        .where(DiscussionMessage.thread_id == threadId)
        .order_by(DiscussionMessage.created_at.desc(), DiscussionMessage.id.desc())
        .offset(offset)
        .limit(limit + 1)
    )
    page_rows = list(rows)
    has_more = len(page_rows) > limit
    return {
        "items": [_message_out(row) for row in reversed(page_rows[:limit])],
        "nextOffset": offset + limit if has_more else None,
        "hasMore": has_more,
    }


@router.post("/threads/{threadId}/messages", response_model=MessageOut, status_code=201)
async def create_message(
    threadId: UUID, body: MessageCreate, user: CurrentUser, session: SessionDep
):
    thread = await _authorized_thread(session, user.id, threadId)
    message = DiscussionMessage(thread_id=threadId, author_id=user.id, body=body.body.strip())
    if not message.body:
        raise HTTPException(status_code=422, detail="Message cannot be blank")
    session.add(message)
    await session.flush()
    await append_event(
        session,
        event_id=uuid4(),
        project_id=thread.project_id,
        event_type="discussion.message",
        actor_id=user.id,
        payload={"threadId": str(threadId), "messageId": str(message.id)},
    )
    await session.commit()
    await session.refresh(message)
    return _message_out(message)


@router.get("/projects/{projectId}/decisions", response_model=Page[DecisionOut])
async def list_decisions(
    projectId: UUID,
    user: CurrentUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(status_code=403, detail="Project membership required")
    rows = await session.scalars(
        select(Decision)
        .where(Decision.project_id == projectId)
        .order_by(Decision.created_at.desc(), Decision.id.desc())
        .offset(offset)
        .limit(limit + 1)
    )
    return _page(list(rows), offset, limit, _decision_out)


@router.post("/projects/{projectId}/decisions", response_model=DecisionOut, status_code=201)
async def create_decision(
    projectId: UUID, body: DecisionCreate, user: CurrentUser, session: SessionDep
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(status_code=403, detail="Project membership required")
    if body.supersedesId:
        previous = await session.get(Decision, body.supersedesId)
        if previous is None or previous.project_id != projectId:
            raise HTTPException(
                status_code=422, detail="Superseded decision must belong to this project"
            )
    row = Decision(
        project_id=projectId,
        title=body.title.strip(),
        decision_text=body.decision.strip(),
        rationale=body.rationale.strip() if body.rationale else None,
        author_id=user.id,
        supersedes_id=body.supersedesId,
    )
    if not row.title or not row.decision_text:
        raise HTTPException(status_code=422, detail="Decision title and text cannot be blank")
    session.add(row)
    await session.flush()
    await append_event(
        session,
        event_id=uuid4(),
        project_id=projectId,
        event_type="decision.recorded",
        actor_id=user.id,
        payload={
            "decisionId": str(row.id),
            "title": row.title,
            "supersedesId": str(row.supersedes_id) if row.supersedes_id else None,
        },
    )
    await session.commit()
    await session.refresh(row)
    return _decision_out(row)
