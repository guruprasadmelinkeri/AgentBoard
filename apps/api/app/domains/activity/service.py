import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.activity.models import ActivityEvent
from app.domains.identity.models import Project


class EventConflict(Exception):
    """An idempotency key was reused for a different event."""


async def append_event(
    session: AsyncSession,
    *,
    event_id: uuid.UUID,
    project_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    actor_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    occurred_at: datetime | None = None,
) -> ActivityEvent:
    """Append within the caller's transaction; never commits the session."""
    occurred_at = occurred_at or datetime.now(UTC)

    def matches(prior: ActivityEvent) -> bool:
        return (
            prior.project_id == project_id
            and prior.event_type == event_type
            and prior.payload == payload
            and prior.actor_id == actor_id
            and prior.task_id == task_id
        )

    prior = await session.get(ActivityEvent, event_id)
    if prior is not None:
        if not matches(prior):
            raise EventConflict("Event ID already belongs to different event content")
        return prior

    project = await session.scalar(
        select(Project).where(Project.id == project_id).with_for_update()
    )
    if project is None:
        raise LookupError("Project not found")

    # Recheck after acquiring the project lock so retries observe the committed event.
    prior = await session.get(ActivityEvent, event_id)
    if prior is not None:
        if not matches(prior):
            raise EventConflict("Event ID already belongs to different event content")
        return prior

    try:
        # The savepoint keeps the sequence increment atomic if a globally unique
        # event ID races with an append for another project.
        async with session.begin_nested():
            project.activity_sequence += 1
            event = ActivityEvent(
                event_id=event_id,
                project_id=project_id,
                task_id=task_id,
                actor_id=actor_id,
                event_type=event_type,
                occurred_at=occurred_at,
                sequence=project.activity_sequence,
                payload=payload,
            )
            session.add(event)
            await session.flush()
        return event
    except IntegrityError:
        prior = await session.get(ActivityEvent, event_id)
        if prior is None:
            raise
        if not matches(prior):
            raise EventConflict("Event ID already belongs to different event content")
        return prior
