from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.identity.models import Project, ProjectMembership, TeamMembership


async def is_team_member(session: AsyncSession, user_id: UUID, team_id: UUID) -> bool:
    query = select(
        exists().where(TeamMembership.user_id == user_id, TeamMembership.team_id == team_id)
    )
    return bool(await session.scalar(query))


async def can_access_project(session: AsyncSession, user_id: UUID, project_id: UUID) -> bool:
    query = select(
        exists().where(
            Project.id == project_id,
            Project.team_id == TeamMembership.team_id,
            TeamMembership.user_id == user_id,
        )
    ).where(
        exists().where(
            ProjectMembership.project_id == project_id, ProjectMembership.user_id == user_id
        )
    )
    return bool(await session.scalar(query))
