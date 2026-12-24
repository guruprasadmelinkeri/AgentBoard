import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_session, get_session_factory
from app.domains.activity.models import ActivityEvent
from app.domains.identity.authorization import can_access_project
from app.domains.identity.models import Project, User, UserSession
from app.domains.identity.routes import SESSION_COOKIE, CurrentUser

router = APIRouter(tags=["activity"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class EventOut(BaseModel):
    eventId: UUID
    projectId: UUID
    taskId: UUID | None
    actorId: UUID | None
    eventType: str
    occurredAt: datetime
    sequence: int
    cursor: str
    payload: dict


class ActivityPage(BaseModel):
    items: list[EventOut]
    nextCursor: str | None
    hasMore: bool


def _cursor(project_id: UUID, sequence: int) -> str:
    raw = f"{project_id}:{sequence}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str | None, project_id: UUID, *, default: int = 0) -> int:
    if value is None:
        return default
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
        cursor_project, sequence = raw.rsplit(":", 1)
        if UUID(cursor_project) != project_id or int(sequence) < 0:
            raise ValueError
        return int(sequence)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid project activity cursor") from exc


def _event_out(event: ActivityEvent) -> EventOut:
    return EventOut(
        eventId=event.event_id,
        projectId=event.project_id,
        taskId=event.task_id,
        actorId=event.actor_id,
        eventType=event.event_type,
        occurredAt=event.occurred_at,
        sequence=event.sequence,
        cursor=_cursor(event.project_id, event.sequence),
        payload=event.payload,
    )


@router.get("/activity", response_model=ActivityPage)
async def replay_activity(
    projectId: UUID,
    user: CurrentUser,
    session: SessionDep,
    after: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(status_code=403, detail="Project membership required")
    after_sequence = _decode_cursor(after, projectId)
    current_sequence = await session.scalar(
        select(Project.activity_sequence).where(Project.id == projectId)
    )
    if after_sequence > int(current_sequence or 0):
        raise HTTPException(status_code=400, detail="Activity cursor is ahead of the project")
    result = await session.scalars(
        select(ActivityEvent)
        .where(ActivityEvent.project_id == projectId, ActivityEvent.sequence > after_sequence)
        .order_by(ActivityEvent.sequence)
        .limit(limit)
    )
    events = list(result)
    has_more = False
    if len(events) == limit:
        has_more = bool(
            await session.scalar(
                select(ActivityEvent.event_id)
                .where(
                    ActivityEvent.project_id == projectId,
                    ActivityEvent.sequence > events[-1].sequence,
                )
                .limit(1)
            )
        )
    return ActivityPage(
        items=[_event_out(event) for event in events],
        nextCursor=_cursor(projectId, events[-1].sequence) if events else None,
        hasMore=has_more,
    )


async def _websocket_user(websocket: WebSocket) -> tuple[UUID, UUID] | None:
    raw_token = websocket.cookies.get(SESSION_COOKIE)
    if not raw_token:
        return None
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    async with get_session_factory()() as session:
        row = await session.execute(
            select(User.id, UserSession.id)
            .join(UserSession, UserSession.user_id == User.id)
            .where(UserSession.token_hash == token_hash, UserSession.expires_at > datetime.now(UTC))
        )
        return row.one_or_none()


@router.websocket("/realtime")
async def project_realtime(
    websocket: WebSocket,
):
    if websocket.headers.get("origin") != get_settings().web_origin:
        await websocket.close(code=4403)
        return
    identity = await _websocket_user(websocket)
    if identity is None:
        await websocket.close(code=4401)
        return
    user_id, session_id = identity
    await websocket.accept()
    receive_task = asyncio.create_task(websocket.receive())
    project_id: UUID | None = None
    cursor = 0
    try:
        while True:
            if project_id is None:
                message = await receive_task
                if message["type"] == "websocket.disconnect":
                    return
                receive_task = asyncio.create_task(websocket.receive())
                try:
                    command = json.loads(message.get("text") or "{}")
                    if command.get("type") != "subscribe":
                        raise ValueError
                    project_id = UUID(command["projectId"])
                    cursor = _decode_cursor(command.get("after"), project_id, default=-1)
                except (ValueError, KeyError, TypeError, HTTPException):
                    await websocket.send_json({"type": "error", "code": "invalid_subscription"})
                    project_id = None
                    continue
                async with get_session_factory()() as session:
                    if not await can_access_project(session, user_id, project_id):
                        await websocket.send_json({"type": "error", "code": "forbidden_project"})
                        project_id = None
                        continue
                    if cursor == -1:
                        cursor = int(
                            await session.scalar(
                                select(Project.activity_sequence).where(Project.id == project_id)
                            )
                            or 0
                        )
                    elif cursor > int(
                        await session.scalar(
                            select(Project.activity_sequence).where(Project.id == project_id)
                        )
                        or 0
                    ):
                        await websocket.send_json({"type": "error", "code": "invalid_cursor"})
                        project_id = None
                        continue
                await websocket.send_json({"type": "subscribed", "projectId": str(project_id)})
                continue

            async with get_session_factory()() as session:
                valid_session = await session.scalar(
                    select(UserSession.id).where(
                        UserSession.id == session_id,
                        UserSession.user_id == user_id,
                        UserSession.expires_at > datetime.now(UTC),
                    )
                )
                authorized = valid_session is not None and await can_access_project(
                    session, user_id, project_id
                )
                if not authorized:
                    await websocket.close(code=4403)
                    return
                result = await session.scalars(
                    select(ActivityEvent)
                    .where(ActivityEvent.project_id == project_id, ActivityEvent.sequence > cursor)
                    .order_by(ActivityEvent.sequence)
                    .limit(100)
                )
                events = list(result)
                for event in events:
                    await websocket.send_json(_event_out(event).model_dump(mode="json"))
                    cursor = event.sequence

            if receive_task.done():
                message = receive_task.result()
                if message["type"] == "websocket.disconnect":
                    return
                # ACKs are advisory; durable event rows remain the replay authority.
                try:
                    command = json.loads(message.get("text") or "{}")
                    if command.get("type") == "ack":
                        ack_cursor = _decode_cursor(command.get("cursor"), project_id)
                        if ack_cursor <= cursor:
                            cursor = max(cursor, ack_cursor)
                except (ValueError, TypeError, HTTPException):
                    pass
                receive_task = asyncio.create_task(websocket.receive())
            try:
                await asyncio.wait_for(asyncio.shield(receive_task), timeout=0.5)
            except TimeoutError:
                continue
            except WebSocketDisconnect:
                return
    except WebSocketDisconnect:
        return
    finally:
        if not receive_task.done():
            receive_task.cancel()
