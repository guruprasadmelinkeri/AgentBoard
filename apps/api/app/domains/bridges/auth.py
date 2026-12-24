import hashlib
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.bridges.models import Bridge
from app.domains.identity.authorization import can_access_project


def hash_credential(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def bridge_for_credential(
    bridge_id: UUID, authorization: str | None, session: AsyncSession
) -> Bridge:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bridge credential required")
    credential = authorization.removeprefix("Bearer ").strip()
    if not credential or len(credential) > 256:
        raise HTTPException(401, "Bridge credential is invalid")
    bridge = await session.scalar(
        select(Bridge).where(
            Bridge.id == bridge_id,
            Bridge.credential_hash == hash_credential(credential),
        )
    )
    if bridge is None or bridge.revoked_at is not None:
        raise HTTPException(401, "Bridge credential is invalid or revoked")
    if not await can_access_project(session, bridge.member_id, bridge.project_id):
        bridge.revoked_at = datetime.now(UTC)
        await session.commit()
        raise HTTPException(401, "Bridge project membership has been revoked")
    return bridge
