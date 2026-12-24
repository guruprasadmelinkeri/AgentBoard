import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.domains.identity.authorization import can_access_project, is_team_member
from app.domains.identity.models import Project, ProjectMembership, Team, TeamMembership, User


@pytest.mark.asyncio
async def test_access_requires_current_team_and_project_membership() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(issuer="https://id.example", subject="u1")
        other = User(issuer="https://id.example", subject="u2")
        team = Team(name="Team A")
        session.add_all([user, other, team])
        await session.flush()
        project = Project(name="Project A", team_id=team.id)
        session.add(project)
        await session.flush()
        session.add_all(
            [
                TeamMembership(user_id=user.id, team_id=team.id),
                ProjectMembership(user_id=user.id, project_id=project.id),
            ]
        )
        await session.commit()
        assert await is_team_member(session, user.id, team.id)
        assert await can_access_project(session, user.id, project.id)
        assert not await is_team_member(session, other.id, team.id)
        assert not await can_access_project(session, other.id, project.id)
        await session.execute(
            ProjectMembership.__table__.delete().where(ProjectMembership.user_id == user.id)
        )
        await session.commit()
        assert not await can_access_project(session, user.id, project.id)
    await engine.dispose()
