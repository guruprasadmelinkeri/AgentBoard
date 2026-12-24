import json
import secrets
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.domains.activity.models import ActivityEvent
from app.domains.activity.routes import _cursor
from app.domains.activity.service import EventConflict, append_event
from app.domains.bridges.auth import bridge_for_credential, hash_credential
from app.domains.bridges.models import Bridge
from app.domains.discussions.models import Decision, DiscussionMessage, DiscussionThread
from app.domains.identity.authorization import can_access_project
from app.domains.identity.models import Project, ProjectMembership, TeamMembership
from app.domains.identity.routes import CurrentUser
from app.domains.tasks.models import Task, TaskDecisionContext, TaskThreadContext

router = APIRouter(tags=["bridges"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
SUPPORTED_PROTOCOL_VERSION = "1"
EVENT_TYPES = {
    "agent.progress",
    "agent.question",
    "agent.blocker",
    "repository.change",
}


class BridgePairRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    protocolVersion: str = Field(min_length=1, max_length=16)


class BridgePairResponse(BaseModel):
    id: UUID
    projectId: UUID
    memberId: UUID
    name: str
    protocolVersion: str
    credential: str


class BridgeStatus(BaseModel):
    id: UUID
    projectId: UUID
    memberId: UUID
    name: str
    protocolVersion: str
    lastSeenAt: datetime | None
    revokedAt: datetime | None


class HeartbeatRequest(BaseModel):
    protocolVersion: str = Field(min_length=1, max_length=16)
    lastCursor: str | None = Field(default=None, max_length=512)


class BridgeEventRequest(BaseModel):
    eventId: UUID
    taskId: UUID | None = None
    eventType: str
    payload: dict = Field(max_length=100)


class BridgeEventResponse(BaseModel):
    eventId: UUID
    cursor: str
    sequence: int
    duplicate: bool


class DecisionContext(BaseModel):
    id: UUID
    title: str
    decision: str
    rationale: str | None


class ThreadMessageContext(BaseModel):
    id: UUID
    body: str = Field(max_length=2000)
    createdAt: datetime


class ThreadContext(BaseModel):
    threadId: UUID
    title: str
    messages: list[ThreadMessageContext] = Field(max_length=5)


class TaskOffer(BaseModel):
    id: UUID
    projectId: UUID
    ownerId: UUID
    title: str
    goal: str
    acceptanceCriteria: str
    status: str
    revision: int
    decisions: list[DecisionContext] = Field(max_length=10)
    threads: list[ThreadContext] = Field(max_length=5)


class BridgeTaskState(BaseModel):
    id: UUID
    projectId: UUID
    ownerId: UUID | None
    status: str
    revision: int


async def _project_lead(session: AsyncSession, project_id: UUID, user_id: UUID) -> bool:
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


@router.post("/projects/{projectId}/bridges", response_model=BridgePairResponse, status_code=201)
async def pair_bridge(
    projectId: UUID,
    body: BridgePairRequest,
    user: CurrentUser,
    session: SessionDep,
):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(403, "Project membership required")
    if body.protocolVersion != SUPPORTED_PROTOCOL_VERSION:
        raise HTTPException(426, "Unsupported bridge protocol version")
    bridge_id = secrets.token_bytes(16).hex()
    # Credential material is only returned during pairing and is never stored in plaintext.
    credential = f"ab_{bridge_id}.{secrets.token_urlsafe(32)}"
    parsed_id = UUID(hex=bridge_id)
    bridge = Bridge(
        id=parsed_id,
        project_id=projectId,
        member_id=user.id,
        name=body.name.strip(),
        credential_hash=hash_credential(credential),
        protocol_version=body.protocolVersion,
    )
    if not bridge.name:
        raise HTTPException(422, "Bridge name cannot be blank")
    session.add(bridge)
    await session.commit()
    return BridgePairResponse(
        id=parsed_id,
        projectId=projectId,
        memberId=user.id,
        name=bridge.name,
        protocolVersion=bridge.protocol_version,
        credential=credential,
    )


@router.get("/projects/{projectId}/bridges", response_model=list[BridgeStatus])
async def list_project_bridges(projectId: UUID, user: CurrentUser, session: SessionDep):
    if not await can_access_project(session, user.id, projectId):
        raise HTTPException(403, "Project membership required")
    bridges = await session.scalars(
        select(Bridge).where(Bridge.project_id == projectId).order_by(Bridge.created_at.desc())
    )
    return [
        BridgeStatus(
            id=bridge.id,
            projectId=bridge.project_id,
            memberId=bridge.member_id,
            name=bridge.name,
            protocolVersion=bridge.protocol_version,
            lastSeenAt=bridge.last_seen_at,
            revokedAt=bridge.revoked_at,
        )
        for bridge in bridges
    ]


@router.delete("/bridges/{bridgeId}", status_code=204)
async def revoke_bridge(
    bridgeId: UUID,
    user: CurrentUser,
    session: SessionDep,
):
    bridge = await session.get(Bridge, bridgeId)
    if bridge is None:
        raise HTTPException(404, "Bridge not found")
    if bridge.member_id != user.id and not await _project_lead(session, bridge.project_id, user.id):
        raise HTTPException(403, "Bridge owner or project lead required")
    bridge.revoked_at = datetime.now(UTC)
    await session.commit()


@router.post("/bridges/{bridgeId}/heartbeat")
async def bridge_heartbeat(
    bridgeId: UUID,
    body: HeartbeatRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await bridge_for_credential(bridgeId, authorization, session)
    if body.protocolVersion != bridge.protocol_version:
        raise HTTPException(426, "Bridge protocol version mismatch")
    bridge.last_seen_at = datetime.now(UTC)
    await session.commit()
    return {"id": bridge.id, "status": "connected", "serverTime": bridge.last_seen_at}


@router.get("/bridges/{bridgeId}/tasks", response_model=list[TaskOffer])
async def bridge_task_offers(
    bridgeId: UUID,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await bridge_for_credential(bridgeId, authorization, session)
    bridge.last_seen_at = datetime.now(UTC)
    tasks = await session.scalars(
        select(Task)
        .where(
            Task.project_id == bridge.project_id,
            Task.owner_id == bridge.member_id,
            Task.status == "AwaitingApproval",
        )
        .order_by(Task.updated_at, Task.id)
        .limit(100)
    )
    await session.commit()
    offers = []
    for task in tasks:
        decisions = await session.scalars(
            select(Decision)
            .join(TaskDecisionContext, TaskDecisionContext.decision_id == Decision.id)
            .where(
                TaskDecisionContext.task_id == task.id,
                Decision.project_id == bridge.project_id,
            )
            .order_by(Decision.created_at, Decision.id)
            .limit(10)
        )
        threads = await session.scalars(
            select(DiscussionThread)
            .join(TaskThreadContext, TaskThreadContext.thread_id == DiscussionThread.id)
            .where(
                TaskThreadContext.task_id == task.id,
                DiscussionThread.project_id == bridge.project_id,
            )
            .order_by(DiscussionThread.created_at, DiscussionThread.id)
            .limit(5)
        )
        thread_context = []
        for thread in threads:
            messages = await session.scalars(
                select(DiscussionMessage)
                .where(DiscussionMessage.thread_id == thread.id)
                .order_by(DiscussionMessage.created_at.desc(), DiscussionMessage.id.desc())
                .limit(5)
            )
            thread_context.append(
                ThreadContext(
                    threadId=thread.id,
                    title=thread.title,
                    messages=[
                        ThreadMessageContext(
                            id=message.id,
                            body=message.body[:2000],
                            createdAt=message.created_at,
                        )
                        for message in reversed(list(messages))
                    ],
                )
            )
        offers.append(
            TaskOffer(
                id=task.id,
                projectId=task.project_id,
                ownerId=task.owner_id,
                title=task.title,
                goal=task.goal,
                acceptanceCriteria=task.acceptance_criteria,
                status=task.status,
                revision=task.revision,
                decisions=[
                    DecisionContext(
                        id=decision.id,
                        title=decision.title,
                        decision=decision.decision_text,
                        rationale=decision.rationale,
                    )
                    for decision in decisions
                ],
                threads=thread_context,
            )
        )
    return offers


@router.get("/bridges/{bridgeId}/tasks/{taskId}", response_model=BridgeTaskState)
async def bridge_task_state(
    bridgeId: UUID,
    taskId: UUID,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await bridge_for_credential(bridgeId, authorization, session)
    task = await session.scalar(select(Task).where(Task.id == taskId))
    if task is None:
        raise HTTPException(404, "Task not found")
    if task.project_id != bridge.project_id or task.owner_id != bridge.member_id:
        raise HTTPException(403, "Task is not assigned to this bridge owner and project")
    return BridgeTaskState(
        id=task.id,
        projectId=task.project_id,
        ownerId=task.owner_id,
        status=task.status,
        revision=task.revision,
    )


@router.post("/bridges/{bridgeId}/events", response_model=BridgeEventResponse)
async def ingest_bridge_event(
    bridgeId: UUID,
    body: BridgeEventRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
):
    bridge = await bridge_for_credential(bridgeId, authorization, session)
    if body.eventType not in EVENT_TYPES:
        raise HTTPException(422, "Unsupported bridge event type")
    if len(json.dumps(body.payload, ensure_ascii=False, separators=(",", ":"))) > 20_000:
        raise HTTPException(413, "Bridge event payload is too large")
    duplicate = await session.get(ActivityEvent, body.eventId) is not None
    if duplicate:
        try:
            event = await append_event(
                session,
                event_id=body.eventId,
                project_id=bridge.project_id,
                task_id=body.taskId,
                actor_id=bridge.member_id,
                event_type=body.eventType,
                payload=body.payload,
            )
        except EventConflict as exc:
            raise HTTPException(409, "Event ID was already used for different content") from exc
        bridge.last_seen_at = datetime.now(UTC)
        await session.commit()
        return BridgeEventResponse(
            eventId=event.event_id,
            cursor=_cursor(event.project_id, event.sequence),
            sequence=event.sequence,
            duplicate=True,
        )
    if body.taskId is not None:
        task = await session.scalar(select(Task).where(Task.id == body.taskId))
        if (
            task is None
            or task.project_id != bridge.project_id
            or task.owner_id != bridge.member_id
        ):
            raise HTTPException(403, "Task is not assigned to this bridge owner and project")
        if body.eventType.startswith("agent.") and task.status != "InProgress":
            raise HTTPException(409, "Agent events require an approved in-progress task")
    try:
        event = await append_event(
            session,
            event_id=body.eventId,
            project_id=bridge.project_id,
            task_id=body.taskId,
            actor_id=bridge.member_id,
            event_type=body.eventType,
            payload=body.payload,
        )
    except EventConflict as exc:
        raise HTTPException(409, "Event ID was already used for different content") from exc
    bridge.last_seen_at = datetime.now(UTC)
    await session.commit()
    return BridgeEventResponse(
        eventId=event.event_id,
        cursor=_cursor(event.project_id, event.sequence),
        sequence=event.sequence,
        duplicate=duplicate,
    )
