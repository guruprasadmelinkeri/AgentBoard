import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security, status
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse

from app.core.config import get_settings
from app.db.session import get_session
from app.domains.identity.authorization import is_team_member
from app.domains.identity.models import (
    Project,
    ProjectMembership,
    Team,
    TeamInvitation,
    TeamMembership,
    User,
    UserSession,
)

router = APIRouter(prefix="/auth", tags=["identity"])
teams_router = APIRouter(tags=["teams and projects"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
SESSION_COOKIE = "agentboard_session"
SESSION_LIFETIME = timedelta(days=14)
INVITATION_LIFETIME = timedelta(days=7)
session_cookie_scheme = APIKeyCookie(
    name=SESSION_COOKIE, scheme_name="sessionCookie", auto_error=False
)


class UserOut(BaseModel):
    id: UUID
    email: str
    displayName: str


class TeamCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class TeamOut(BaseModel):
    id: UUID
    name: str
    role: str


class ProjectOut(BaseModel):
    id: UUID
    teamId: UUID
    name: str


class InvitationOut(BaseModel):
    token: str
    expiresAt: datetime


class AcceptInvitation(BaseModel):
    token: str = Field(min_length=32, max_length=128)


def _oidc_client():
    settings = get_settings()
    if not all((settings.oidc_discovery_url, settings.oidc_client_id, settings.oidc_client_secret)):
        raise HTTPException(status_code=503, detail="OIDC authentication is not configured")
    oauth = OAuth()
    return oauth.register(
        name="oidc",
        server_metadata_url=settings.oidc_discovery_url,
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
    )


async def get_current_user(
    request: Request,
    session: SessionDep,
    raw_token: Annotated[str | None, Security(session_cookie_scheme)],
) -> User:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if request.headers.get("origin") != get_settings().web_origin:
            raise HTTPException(status_code=403, detail="Request origin is not allowed")
    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required")
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    result = await session.execute(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(UserSession.token_hash == token_hash, UserSession.expires_at > datetime.now(UTC))
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("/login")
async def login(request: Request):
    settings = get_settings()
    client = _oidc_client()
    redirect_uri = settings.oidc_redirect_uri
    return await client.authorize_redirect(request, redirect_uri)


@router.get("/callback")
async def callback(request: Request, session: SessionDep):
    client = _oidc_client()
    try:
        token = await client.authorize_access_token(request)
        claims = token.get("userinfo")
        if not claims:
            claims = await client.parse_id_token(request, token)
    except Exception as exc:
        # Provider and state-validation details are not returned to the browser.
        raise HTTPException(
            status_code=400, detail="OIDC authorization could not be completed"
        ) from exc

    expected_issuer = get_settings().oidc_issuer or client.server_metadata.get("issuer")
    token_issuer = claims.get("iss")
    if token_issuer and expected_issuer and token_issuer != expected_issuer:
        raise HTTPException(
            status_code=400, detail="OIDC issuer did not match the configured provider"
        )
    issuer = token_issuer or expected_issuer
    subject = claims.get("sub")
    if not issuer or not subject:
        raise HTTPException(
            status_code=400, detail="OIDC identity is missing its issuer or subject"
        )

    result = await session.execute(
        select(User).where(User.issuer == issuer, User.subject == subject)
    )
    user = result.scalar_one_or_none()
    email = str(claims.get("email") or "")
    display_name = str(claims.get("name") or claims.get("preferred_username") or email or subject)
    if user is None:
        user = User(issuer=issuer, subject=subject, email=email, display_name=display_name)
        session.add(user)
    else:
        user.email = email
        user.display_name = display_name
    await session.flush()
    raw_session = secrets.token_urlsafe(32)
    session.add(
        UserSession(
            token_hash=hashlib.sha256(raw_session.encode()).hexdigest(),
            user_id=user.id,
            expires_at=datetime.now(UTC) + SESSION_LIFETIME,
        )
    )
    await session.commit()
    request.session.clear()
    response = RedirectResponse(get_settings().web_origin, status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        SESSION_COOKIE,
        raw_session,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=get_settings().session_cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, session: SessionDep, user: CurrentUser):
    raw_token = request.cookies.get(SESSION_COOKIE)
    if raw_token:
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        row = await session.scalar(
            select(UserSession).where(
                UserSession.token_hash == token_hash,
                UserSession.user_id == user.id,
            )
        )
        if row is not None:
            await session.delete(row)
            await session.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return response


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser):
    return UserOut(id=user.id, email=user.email, displayName=user.display_name)


@teams_router.post("/teams", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(body: TeamCreate, user: CurrentUser, session: SessionDep):
    team = Team(name=body.name.strip())
    if not team.name:
        raise HTTPException(status_code=422, detail="Team name cannot be blank")
    session.add(team)
    await session.flush()
    membership = TeamMembership(team_id=team.id, user_id=user.id, role="owner")
    session.add(membership)
    await session.commit()
    return TeamOut(id=team.id, name=team.name, role=membership.role)


@teams_router.get("/teams", response_model=list[TeamOut])
async def list_teams(user: CurrentUser, session: SessionDep):
    result = await session.execute(
        select(Team, TeamMembership.role)
        .join(TeamMembership, TeamMembership.team_id == Team.id)
        .where(TeamMembership.user_id == user.id)
        .order_by(Team.name)
    )
    return [TeamOut(id=team.id, name=team.name, role=role) for team, role in result.all()]


@teams_router.post("/teams/{team_id}/invitations", response_model=InvitationOut, status_code=201)
async def create_team_invitation(team_id: UUID, user: CurrentUser, session: SessionDep):
    membership = await session.scalar(
        select(TeamMembership).where(
            TeamMembership.team_id == team_id,
            TeamMembership.user_id == user.id,
        )
    )
    if membership is None or membership.role not in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="Team administrator access required")
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + INVITATION_LIFETIME
    session.add(
        TeamInvitation(
            team_id=team_id,
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
            created_by=user.id,
            expires_at=expires_at,
        )
    )
    await session.commit()
    return InvitationOut(token=raw_token, expiresAt=expires_at)


@teams_router.post("/team-invitations/accept", response_model=TeamOut)
async def accept_team_invitation(body: AcceptInvitation, user: CurrentUser, session: SessionDep):
    token_hash = hashlib.sha256(body.token.encode()).hexdigest()
    invitation = await session.scalar(
        select(TeamInvitation)
        .where(
            TeamInvitation.token_hash == token_hash,
            TeamInvitation.accepted_at.is_(None),
            TeamInvitation.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    if invitation is None:
        raise HTTPException(
            status_code=404, detail="Invitation is invalid, expired, or already used"
        )
    membership = await session.scalar(
        select(TeamMembership).where(
            TeamMembership.team_id == invitation.team_id,
            TeamMembership.user_id == user.id,
        )
    )
    if membership is None:
        membership = TeamMembership(team_id=invitation.team_id, user_id=user.id, role="member")
        session.add(membership)
    project_ids = list(
        (
            await session.scalars(select(Project.id).where(Project.team_id == invitation.team_id))
        ).all()
    )
    existing_project_ids = set()
    if project_ids:
        existing_project_ids = set(
            (
                await session.scalars(
                    select(ProjectMembership.project_id).where(
                        ProjectMembership.user_id == user.id,
                        ProjectMembership.project_id.in_(project_ids),
                    )
                )
            ).all()
        )
    session.add_all(
        ProjectMembership(project_id=project_id, user_id=user.id, role="member")
        for project_id in project_ids
        if project_id not in existing_project_ids
    )
    invitation.accepted_at = datetime.now(UTC)
    await session.commit()
    team = await session.get(Team, invitation.team_id)
    return TeamOut(id=team.id, name=team.name, role=membership.role)


@teams_router.get("/teams/{team_id}/projects", response_model=list[ProjectOut])
async def list_team_projects(team_id: UUID, user: CurrentUser, session: SessionDep):
    if not await is_team_member(session, user.id, team_id):
        raise HTTPException(status_code=403, detail="Team membership required")
    result = await session.execute(
        select(Project)
        .join(ProjectMembership, ProjectMembership.project_id == Project.id)
        .where(Project.team_id == team_id, ProjectMembership.user_id == user.id)
        .order_by(Project.name)
    )
    return [
        ProjectOut(id=project.id, teamId=project.team_id, name=project.name)
        for project in result.scalars()
    ]
