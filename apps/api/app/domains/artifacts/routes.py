import base64
import binascii
import hashlib
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.domains.activity.service import append_event
from app.domains.artifacts.models import Artifact, LinkedSession
from app.domains.artifacts.storage import get_object_store
from app.domains.bridges.auth import bridge_for_credential
from app.domains.bridges.models import Bridge
from app.domains.identity.authorization import can_access_project
from app.domains.identity.routes import CurrentUser
from app.domains.tasks.models import Task

router = APIRouter(tags=["artifacts"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
MAX_ARTIFACT_BYTES = 5_000_000
MAX_BASE64_LENGTH = ((MAX_ARTIFACT_BYTES + 2) // 3) * 4


class SessionLinkRequest(BaseModel):
    sessionId: str = Field(min_length=1, max_length=240)
    taskId: UUID | None = None


class SessionUnlinkRequest(BaseModel):
    sessionId: str = Field(min_length=1, max_length=240)


class SessionOut(BaseModel):
    id: UUID
    bridgeId: UUID
    projectId: UUID
    taskId: UUID | None
    sessionId: str
    linkedAt: datetime


class ArtifactUpload(BaseModel):
    eventId: UUID
    artifactType: Literal["transcript", "diff"]
    contentType: Literal["text/plain", "text/markdown", "application/json"] = "text/plain"
    contentBase64: str = Field(min_length=4, max_length=MAX_BASE64_LENGTH)
    sessionId: str | None = Field(default=None, min_length=1, max_length=240)
    taskId: UUID | None = None


class ArtifactOut(BaseModel):
    id: UUID
    projectId: UUID
    taskId: UUID | None
    artifactType: str
    contentType: str
    sha256: str
    byteSize: int
    createdAt: datetime
    duplicate: bool = False


async def _bridge(
    bridge_id: UUID, authorization: str | None, session: AsyncSession
) -> Bridge:
    return await bridge_for_credential(bridge_id, authorization, session)


def _artifact_out(row: Artifact, *, duplicate: bool = False) -> ArtifactOut:
    return ArtifactOut(
        id=row.id,
        projectId=row.project_id,
        taskId=row.task_id,
        artifactType=row.artifact_type,
        contentType=row.content_type,
        sha256=row.sha256,
        byteSize=row.byte_size,
        createdAt=row.created_at,
        duplicate=duplicate,
    )


async def _same_upload(
    session: AsyncSession,
    row: Artifact,
    *,
    body: ArtifactUpload,
    digest: str,
) -> bool:
    linked_session = (
        await session.get(LinkedSession, row.linked_session_id) if row.linked_session_id else None
    )
    expected_task_id = body.taskId or (linked_session.task_id if linked_session else None)
    return (
        row.sha256 == digest
        and row.artifact_type == body.artifactType
        and row.content_type == body.contentType
        and row.task_id == expected_task_id
        and (linked_session.session_key if linked_session else None) == body.sessionId
    )


@router.post("/bridges/{bridgeId}/sessions/link", response_model=SessionOut, status_code=201)
async def link_session(
    bridgeId: UUID,
    body: SessionLinkRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await _bridge(bridgeId, authorization, session)
    if body.taskId is not None:
        task = await session.scalar(select(Task).where(Task.id == body.taskId))
        if (
            task is None
            or task.project_id != bridge.project_id
            or task.owner_id != bridge.member_id
        ):
            raise HTTPException(403, "Task is not assigned to this bridge owner and project")
    row = await session.scalar(
        select(LinkedSession).where(
            LinkedSession.bridge_id == bridge.id,
            LinkedSession.session_key == body.sessionId,
        )
    )
    changed = row is None or row.unlinked_at is not None or row.task_id != body.taskId
    if row is None:
        row = LinkedSession(
            bridge_id=bridge.id,
            project_id=bridge.project_id,
            task_id=body.taskId,
            session_key=body.sessionId,
        )
        session.add(row)
    else:
        row.task_id = body.taskId
        row.linked_at = datetime.now(UTC)
        row.unlinked_at = None
    if changed:
        await session.flush()
        await append_event(
            session,
            event_id=uuid.uuid4(),
            project_id=bridge.project_id,
            task_id=row.task_id,
            actor_id=bridge.member_id,
            event_type="agent.session_linked",
            payload={
                "sessionId": row.session_key,
                "taskId": str(row.task_id) if row.task_id else None,
            },
        )
    await session.commit()
    await session.refresh(row)
    return SessionOut(
        id=row.id,
        bridgeId=row.bridge_id,
        projectId=row.project_id,
        taskId=row.task_id,
        sessionId=row.session_key,
        linkedAt=row.linked_at,
    )


@router.post("/bridges/{bridgeId}/sessions/unlink", status_code=204)
async def unlink_session(
    bridgeId: UUID,
    body: SessionUnlinkRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await _bridge(bridgeId, authorization, session)
    row = await session.scalar(
        select(LinkedSession).where(
            LinkedSession.bridge_id == bridge.id,
            LinkedSession.session_key == body.sessionId,
            LinkedSession.unlinked_at.is_(None),
        )
    )
    if row is not None:
        row.unlinked_at = datetime.now(UTC)
        await append_event(
            session,
            event_id=uuid.uuid4(),
            project_id=bridge.project_id,
            task_id=row.task_id,
            actor_id=bridge.member_id,
            event_type="agent.session_unlinked",
            payload={
                "sessionId": row.session_key,
                "taskId": str(row.task_id) if row.task_id else None,
            },
        )
        await session.commit()


@router.post("/bridges/{bridgeId}/artifacts", response_model=ArtifactOut, status_code=201)
async def upload_artifact(
    bridgeId: UUID,
    body: ArtifactUpload,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await _bridge(bridgeId, authorization, session)
    try:
        content = base64.b64decode(body.contentBase64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "Artifact content must be base64") from exc
    if not content or len(content) > MAX_ARTIFACT_BYTES:
        raise HTTPException(413, "Artifact content must be between 1 byte and 5 MB")
    digest = hashlib.sha256(content).hexdigest()

    prior = await session.scalar(
        select(Artifact).where(
            Artifact.bridge_id == bridge.id,
            Artifact.client_event_id == body.eventId,
        )
    )
    if prior is not None:
        if not await _same_upload(session, prior, body=body, digest=digest):
            raise HTTPException(409, "Artifact event ID was already used for different content")
        return _artifact_out(prior, duplicate=True)

    linked_session = None
    if body.artifactType == "transcript":
        if not body.sessionId:
            raise HTTPException(403, "Transcript upload requires an explicitly linked session")
        linked_session = await session.scalar(
            select(LinkedSession).where(
                LinkedSession.bridge_id == bridge.id,
                LinkedSession.project_id == bridge.project_id,
                LinkedSession.session_key == body.sessionId,
                LinkedSession.unlinked_at.is_(None),
            )
        )
        if linked_session is None:
            raise HTTPException(403, "Transcript upload requires an explicitly linked session")
        if body.taskId is not None and linked_session.task_id not in (None, body.taskId):
            raise HTTPException(403, "Transcript task does not match the linked session")

    task_id = body.taskId or (linked_session.task_id if linked_session else None)
    if task_id is not None:
        task = await session.scalar(select(Task).where(Task.id == task_id))
        if (
            task is None
            or task.project_id != bridge.project_id
            or task.owner_id != bridge.member_id
        ):
            raise HTTPException(
                403, "Artifact task is not assigned to this bridge owner and project"
            )

    row = Artifact(
        project_id=bridge.project_id,
        bridge_id=bridge.id,
        task_id=task_id,
        linked_session_id=linked_session.id if linked_session else None,
        client_event_id=body.eventId,
        artifact_type=body.artifactType,
        object_key=uuid.uuid4().hex,
        content_type=body.contentType,
        sha256=digest,
        byte_size=len(content),
    )
    store = get_object_store()
    stored = False
    try:
        session.add(row)
        await session.flush()
        await store.put(row.object_key, content)
        stored = True
        await append_event(
            session,
            event_id=uuid.uuid4(),
            project_id=bridge.project_id,
            task_id=task_id,
            actor_id=bridge.member_id,
            event_type="artifact.uploaded",
            payload={"artifactId": str(row.id), "artifactType": row.artifact_type},
        )
        await session.commit()
        await session.refresh(row)
    except Exception as exc:
        await session.rollback()
        if stored:
            await store.delete(row.object_key)
        if isinstance(exc, IntegrityError):
            prior = await session.scalar(
                select(Artifact).where(
                    Artifact.bridge_id == bridge.id,
                    Artifact.client_event_id == body.eventId,
                )
            )
            if prior is not None and await _same_upload(
                session, prior, body=body, digest=digest
            ):
                return _artifact_out(prior, duplicate=True)
        raise
    return _artifact_out(row)


@router.get("/artifacts/{artifactId}", response_class=Response)
async def read_artifact(artifactId: UUID, user: CurrentUser, session: SessionDep):
    row = await session.get(Artifact, artifactId)
    if row is None:
        raise HTTPException(404, "Artifact not found")
    if not await can_access_project(session, user.id, row.project_id):
        raise HTTPException(403, "Project membership required")
    try:
        content = await get_object_store().get(row.object_key)
    except FileNotFoundError as exc:
        raise HTTPException(410, "Artifact content is unavailable") from exc
    if len(content) != row.byte_size or hashlib.sha256(content).hexdigest() != row.sha256:
        raise HTTPException(500, "Stored artifact integrity check failed")
    return Response(
        content=content,
        media_type=row.content_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
