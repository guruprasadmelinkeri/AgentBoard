import re
import secrets
import time
from typing import Annotated, Any
from urllib.parse import urlencode
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse

from app.core.config import get_settings
from app.db.session import get_session
from app.domains.activity.service import EventConflict, append_event
from app.domains.identity.authorization import can_access_project
from app.domains.identity.models import (
    GitHubInstallation,
    Project,
    ProjectMembership,
    TeamMembership,
    User,
)
from app.domains.identity.routes import CurrentUser
from app.domains.tasks.models import Task
from app.integrations.github.client import GitHubApiError, GitHubAppClient

router = APIRouter(tags=["GitHub repositories"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
INSTALL_STATE_KEY = "github_app_install"
INSTALL_STATE_LIFETIME = 600


class GitHubRepositoryOut(BaseModel):
    id: int
    fullName: str
    defaultBranch: str


class LinkedRepositoryOut(GitHubRepositoryOut):
    projectId: UUID
    status: str


class PullRequestCreate(BaseModel):
    taskRevision: int = Field(ge=1)
    headBranch: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(default="", max_length=60000)


class PullRequestOut(BaseModel):
    number: int
    url: str
    title: str
    state: str
    headBranch: str
    baseBranch: str


def _github_client() -> GitHubAppClient:
    try:
        return GitHubAppClient(get_settings())
    except Exception as exc:
        raise HTTPException(status_code=503, detail="GitHub App is not configured") from exc


async def _team_role(session: AsyncSession, user: User, team_id: UUID) -> str:
    role = await session.scalar(
        select(TeamMembership.role).where(
            TeamMembership.team_id == team_id,
            TeamMembership.user_id == user.id,
        )
    )
    if role is None:
        raise HTTPException(status_code=403, detail="Team membership required")
    return role


def _as_repository(data: dict[str, Any]) -> GitHubRepositoryOut:
    try:
        return GitHubRepositoryOut(
            id=int(data["id"]),
            fullName=str(data["full_name"]),
            defaultBranch=str(data["default_branch"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail="GitHub returned invalid repository metadata"
        ) from exc


async def _installation_for_team(session: AsyncSession, team_id: UUID) -> GitHubInstallation:
    installation = await session.scalar(
        select(GitHubInstallation).where(
            GitHubInstallation.team_id == team_id,
            GitHubInstallation.status == "connected",
        )
    )
    if installation is None:
        raise HTTPException(status_code=404, detail="GitHub App is not connected to this team")
    return installation


async def _repositories_for_installation(installation_id: int) -> list[GitHubRepositoryOut]:
    try:
        repositories = await _github_client().list_installation_repositories(installation_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="GitHub App is not configured") from exc
    except GitHubApiError as exc:
        code = 503 if exc.status_code >= 500 else 502
        raise HTTPException(
            status_code=code, detail="GitHub repository access is unavailable"
        ) from exc
    return [_as_repository(item) for item in repositories]


@router.get("/teams/{team_id}/github/install")
async def begin_install(team_id: UUID, request: Request, user: CurrentUser, session: SessionDep):
    role = await _team_role(session, user, team_id)
    if role not in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="Team administrator access required")
    settings = get_settings()
    if not settings.github_app_slug or not settings.github_client_id:
        raise HTTPException(status_code=503, detail="GitHub App is not configured")
    state = secrets.token_urlsafe(32)
    request.session[INSTALL_STATE_KEY] = {
        "state": state,
        "team_id": str(team_id),
        "user_id": str(user.id),
        "created_at": int(time.time()),
    }
    installation_url = f"https://github.com/apps/{settings.github_app_slug}/installations/new"
    return RedirectResponse(
        f"{installation_url}?{urlencode({'state': state})}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/github/app/callback")
async def complete_install(
    request: Request,
    state: str,
    user: CurrentUser,
    session: SessionDep,
    code: str | None = None,
    installation_id: int | None = None,
    setup_action: str | None = None,
):
    pending = request.session.get(INSTALL_STATE_KEY)
    if (
        not isinstance(pending, dict)
        or not secrets.compare_digest(str(pending.get("state", "")), state)
        or pending.get("user_id") != str(user.id)
        or int(time.time()) - int(pending.get("created_at", 0)) > INSTALL_STATE_LIFETIME
    ):
        request.session.pop(INSTALL_STATE_KEY, None)
        raise HTTPException(
            status_code=400, detail="GitHub installation state is invalid or expired"
        )
    team_id = UUID(str(pending["team_id"]))
    role = await _team_role(session, user, team_id)
    if role not in {"owner", "admin"}:
        request.session.pop(INSTALL_STATE_KEY, None)
        raise HTTPException(status_code=403, detail="Team administrator access required")
    if setup_action == "request" or not code or installation_id is None:
        request.session.pop(INSTALL_STATE_KEY, None)
        raise HTTPException(
            status_code=409,
            detail=(
                "GitHub installation is awaiting account administrator approval; "
                "retry after approval"
            ),
        )

    client = _github_client()
    try:
        user_token = await client.exchange_user_code(code)
        installation = await client.verify_user_installation(user_token, installation_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="GitHub App is not configured") from exc
    except GitHubApiError as exc:
        raise HTTPException(
            status_code=400, detail="GitHub installation could not be verified"
        ) from exc

    if installation.get("suspended_at"):
        raise HTTPException(status_code=409, detail="GitHub installation is suspended")
    existing = await session.scalar(
        select(GitHubInstallation).where(GitHubInstallation.team_id == team_id)
    )
    used_by_other_team = await session.scalar(
        select(GitHubInstallation).where(
            GitHubInstallation.installation_id == installation_id,
            GitHubInstallation.team_id != team_id,
        )
    )
    if used_by_other_team is not None:
        raise HTTPException(
            status_code=409, detail="GitHub installation is already linked to another team"
        )

    account = installation.get("account") or {}
    if existing is None:
        session.add(
            GitHubInstallation(
                team_id=team_id,
                installation_id=installation_id,
                account_login=str(account.get("login", "")),
                account_type=str(account.get("type", "User")),
                status="connected",
                created_by=user.id,
            )
        )
    else:
        existing.installation_id = installation_id
        existing.account_login = str(account.get("login", ""))
        existing.account_type = str(account.get("type", "User"))
        existing.status = "connected"
        existing.created_by = user.id
    await session.commit()
    request.session.pop(INSTALL_STATE_KEY, None)
    return RedirectResponse(
        f"{get_settings().web_origin}/?github=connected&team_id={team_id}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/teams/{team_id}/github/repositories", response_model=list[GitHubRepositoryOut])
async def list_team_repositories(team_id: UUID, user: CurrentUser, session: SessionDep):
    await _team_role(session, user, team_id)
    installation = await _installation_for_team(session, team_id)
    return await _repositories_for_installation(installation.installation_id)


@router.post(
    "/teams/{team_id}/github/repositories/{repository_id}/link",
    response_model=LinkedRepositoryOut,
    status_code=status.HTTP_201_CREATED,
)
async def link_repository(
    team_id: UUID,
    repository_id: int,
    user: CurrentUser,
    session: SessionDep,
):
    role = await _team_role(session, user, team_id)
    if role not in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="Team administrator access required")
    installation = await _installation_for_team(session, team_id)
    repositories = await _repositories_for_installation(installation.installation_id)
    repository = next((item for item in repositories if item.id == repository_id), None)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository is not accessible to this team")
    existing = await session.scalar(
        select(Project).where(Project.github_repository_id == repository_id)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="Repository is already linked to a project")

    project = Project(
        team_id=team_id,
        name=repository.fullName.rsplit("/", 1)[-1],
        github_repository_id=repository.id,
        github_full_name=repository.fullName,
        github_default_branch=repository.defaultBranch,
        github_status="connected",
    )
    try:
        session.add(project)
        await session.flush()
        team_members = await session.scalars(
            select(TeamMembership.user_id).where(TeamMembership.team_id == team_id)
        )
        session.add_all(
            ProjectMembership(project_id=project.id, user_id=member_id, role="member")
            for member_id in team_members
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        already_linked = await session.scalar(
            select(Project.id).where(Project.github_repository_id == repository_id)
        )
        if already_linked is not None:
            raise HTTPException(
                status_code=409, detail="Repository is already linked to a project"
            ) from None
        raise
    return LinkedRepositoryOut(
        id=repository.id,
        fullName=repository.fullName,
        defaultBranch=repository.defaultBranch,
        projectId=project.id,
        status="connected",
    )


@router.get("/projects/{project_id}/repository", response_model=LinkedRepositoryOut)
async def get_project_repository(project_id: UUID, user: CurrentUser, session: SessionDep):
    if not await can_access_project(session, user.id, project_id):
        raise HTTPException(status_code=403, detail="Project membership required")
    project = await session.get(Project, project_id)
    if project is None or project.github_repository_id is None:
        raise HTTPException(status_code=404, detail="Project has no linked GitHub repository")
    installation = await _installation_for_team(session, project.team_id)
    try:
        repositories = await _github_client().list_installation_repositories(
            installation.installation_id
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="GitHub App is not configured") from exc
    except GitHubApiError as exc:
        project.github_status = (
            "access_revoked" if exc.status_code in {401, 403, 404} else "unavailable"
        )
        await session.commit()
        return LinkedRepositoryOut(
            id=project.github_repository_id,
            fullName=project.github_full_name or "",
            defaultBranch=project.github_default_branch or "",
            projectId=project.id,
            status=project.github_status,
        )
    repository = next(
        (item for item in repositories if int(item.get("id", -1)) == project.github_repository_id),
        None,
    )
    if repository is None:
        project.github_status = "access_revoked"
    else:
        project.github_status = "connected"
        project.github_full_name = str(repository.get("full_name", project.github_full_name))
        project.github_default_branch = str(
            repository.get("default_branch", project.github_default_branch)
        )
    await session.commit()
    return LinkedRepositoryOut(
        id=project.github_repository_id,
        fullName=project.github_full_name or "",
        defaultBranch=project.github_default_branch or "",
        projectId=project.id,
        status=project.github_status,
    )


def _valid_branch_name(value: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}", value)
        and ".." not in value
        and "//" not in value
        and not value.endswith(("/", ".", ".lock"))
        and "@{" not in value
    )


async def _can_prepare_pull_request(session: AsyncSession, project: Project, user: User) -> bool:
    team_role = await session.scalar(
        select(TeamMembership.role).where(
            TeamMembership.team_id == project.team_id,
            TeamMembership.user_id == user.id,
        )
    )
    project_role = await session.scalar(
        select(ProjectMembership.role).where(
            ProjectMembership.project_id == project.id,
            ProjectMembership.user_id == user.id,
        )
    )
    return team_role in {"owner", "admin"} or project_role == "lead"


@router.post(
    "/projects/{project_id}/tasks/{task_id}/pull-request",
    response_model=PullRequestOut,
    status_code=status.HTTP_200_OK,
)
async def create_task_pull_request(
    project_id: UUID,
    task_id: UUID,
    body: PullRequestCreate,
    user: CurrentUser,
    session: SessionDep,
):
    if not await can_access_project(session, user.id, project_id):
        raise HTTPException(status_code=403, detail="Project membership required")
    project = await session.get(Project, project_id)
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None or task.project_id != project_id:
        raise HTTPException(status_code=404, detail="Task not found in this project")
    if task.owner_id != user.id and not await _can_prepare_pull_request(session, project, user):
        raise HTTPException(status_code=403, detail="Task owner or project lead required")
    if task.revision != body.taskRevision:
        raise HTTPException(status_code=409, detail="Task revision is stale")
    if task.status not in {"InProgress", "Review"}:
        raise HTTPException(status_code=409, detail="Task must be in progress before PR creation")
    if (
        project.github_repository_id is None
        or not project.github_full_name
        or not project.github_default_branch
        or project.github_status != "connected"
    ):
        raise HTTPException(status_code=409, detail="Project GitHub repository is unavailable")
    if not _valid_branch_name(body.headBranch):
        raise HTTPException(status_code=422, detail="Git branch name is invalid")
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Pull request title cannot be blank")
    if body.headBranch == project.github_default_branch:
        raise HTTPException(status_code=422, detail="A pull request needs a different head branch")

    installation = await _installation_for_team(session, project.team_id)
    try:
        result = await _github_client().create_pull_request(
            installation.installation_id,
            project.github_full_name,
            body.headBranch,
            project.github_default_branch,
            title,
            body.body,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="GitHub App is not configured") from exc
    except GitHubApiError as exc:
        if exc.status_code in {401, 404}:
            project.github_status = "access_revoked"
            await session.commit()
            raise HTTPException(
                status_code=409,
                detail="GitHub repository access is unavailable; reconnect the installation",
            ) from exc
        if exc.status_code == 403:
            raise HTTPException(
                status_code=409,
                detail="Grant the GitHub App Pull requests write permission and reconnect",
            ) from exc
        if exc.status_code == 422:
            raise HTTPException(
                status_code=422,
                detail="GitHub could not create a pull request from that branch",
            ) from exc
        raise HTTPException(
            status_code=503, detail="GitHub pull request service is unavailable"
        ) from exc

    try:
        number = int(result["number"])
        url = str(result["html_url"])
        head_branch = str(result["head"]["ref"])
        base_branch = str(result["base"]["ref"])
        title = str(result["title"])
        state_value = str(result["state"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail="GitHub returned invalid pull request metadata"
        ) from exc
    if head_branch != body.headBranch or base_branch != project.github_default_branch:
        raise HTTPException(status_code=502, detail="GitHub returned a mismatched pull request")

    event_payload = {
        "taskId": str(task.id),
        "pullRequestNumber": number,
        "url": url,
        "headBranch": head_branch,
        "baseBranch": base_branch,
    }
    try:
        await append_event(
            session,
            event_id=uuid5(
                NAMESPACE_URL,
                f"agentboard:task-pr:{task.id}:{head_branch}:{base_branch}",
            ),
            project_id=project.id,
            task_id=task.id,
            actor_id=user.id,
            event_type="task.pull_request_created",
            payload=event_payload,
        )
        await session.commit()
    except EventConflict as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409, detail="Pull request event conflicts with prior activity"
        ) from exc

    return PullRequestOut(
        number=number,
        url=url,
        title=title,
        state=state_value,
        headBranch=head_branch,
        baseBranch=base_branch,
    )
