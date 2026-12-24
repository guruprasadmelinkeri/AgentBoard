import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.db.base import Base
from app.db.session import get_session
from app.domains.activity.models import ActivityEvent
from app.domains.identity.models import (
    GitHubInstallation,
    Project,
    ProjectMembership,
    Team,
    TeamMembership,
    User,
    UserSession,
)
from app.domains.projects import github_routes
from app.domains.tasks.models import Task
from app.integrations.github.client import GitHubApiError, GitHubAppClient
from app.main import app


@pytest.mark.asyncio
async def test_github_app_client_uses_user_verification_and_metadata_only_token() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_key = private_key.public_key()
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        assert request.headers["user-agent"] == "AgentBoard/0.1"
        if request.url.path == "/login/oauth/access_token":
            assert request.headers["accept"] == "application/json"
            return httpx.Response(200, json={"access_token": "user-token"})
        if request.url.path == "/user/installations/987":
            assert request.headers["authorization"] == "Bearer user-token"
            return httpx.Response(200, json={"id": 987, "app_id": 456})
        if request.url.path == "/app/installations/987/access_tokens":
            app_jwt = request.headers["authorization"].removeprefix("Bearer ")
            claims = jwt.decode(app_jwt, public_key, algorithms=["RS256"], issuer="456")
            assert claims["exp"] - claims["iat"] < 600
            assert request.read() == b'{"permissions":{"metadata":"read"}}'
            return httpx.Response(201, json={"token": "installation-token"})
        if request.url.path == "/installation/repositories":
            assert request.headers["authorization"] == "Bearer installation-token"
            return httpx.Response(
                200,
                json={
                    "total_count": 1,
                    "repositories": [
                        {
                            "id": 123456,
                            "full_name": "sample-org/existing-repo",
                            "default_branch": "main",
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected GitHub request: {request.method} {request.url}")

    settings = Settings(
        github_app_id="456",
        github_client_id="client-id",
        github_client_secret="client-secret",
        github_app_private_key=private_pem,
        github_callback_uri="https://agentboard.test/api/v1/github/app/callback",
    )
    client = GitHubAppClient(settings, transport=httpx.MockTransport(handler))

    user_token = await client.exchange_user_code("oauth-code")
    installation = await client.verify_user_installation(user_token, 987)
    repositories = await client.list_installation_repositories(installation["id"])

    assert len(observed) == 4
    assert repositories[0]["full_name"] == "sample-org/existing-repo"


@pytest.mark.asyncio
async def test_github_app_client_requests_only_pr_write_and_reuses_same_head_pr() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_key = private_key.public_key()
    pull_requests: list[dict[str, object]] = []
    create_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal create_calls
        if request.url.path == "/app/installations/987/access_tokens":
            app_jwt = request.headers["authorization"].removeprefix("Bearer ")
            jwt.decode(app_jwt, public_key, algorithms=["RS256"], issuer="456")
            assert request.read() == (
                b'{"permissions":{"metadata":"read","pull_requests":"write"}}'
            )
            return httpx.Response(201, json={"token": "pull-request-token"})
        if request.url.path == "/repos/sample-org/existing-repo/pulls":
            assert request.headers["authorization"] == "Bearer pull-request-token"
            if request.method == "GET":
                return httpx.Response(200, json=pull_requests)
            create_calls += 1
            request_data = request.read().decode()
            assert '"head":"agentboard/task-123"' in request_data
            assert '"base":"main"' in request_data
            pull_request = {
                "number": 42,
                "html_url": "https://github.com/sample-org/existing-repo/pull/42",
                "title": "Task work",
                "state": "open",
                "head": {"ref": "agentboard/task-123"},
                "base": {"ref": "main"},
            }
            pull_requests.append(pull_request)
            return httpx.Response(201, json=pull_request)
        raise AssertionError(f"Unexpected GitHub request: {request.method} {request.url}")

    client = GitHubAppClient(
        Settings(
            github_app_id="456",
            github_client_id="client-id",
            github_client_secret="client-secret",
            github_app_private_key=private_pem,
            github_api_base="https://api.github.test",
        ),
        transport=httpx.MockTransport(handler),
    )
    first = await client.create_pull_request(
        987,
        "sample-org/existing-repo",
        "agentboard/task-123",
        "main",
        "Task work",
        "Review requested",
    )
    retry = await client.create_pull_request(
        987,
        "sample-org/existing-repo",
        "agentboard/task-123",
        "main",
        "Task work",
        "Review requested",
    )
    assert first["number"] == retry["number"] == 42
    assert create_calls == 1


@pytest.mark.asyncio
async def test_github_app_install_link_repository_and_access(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    raw_session = secrets.token_urlsafe(32)
    async with factory() as session:
        user = User(issuer="https://id.example", subject="github-admin")
        team = Team(name="GitHub team")
        other_team = Team(name="Other team")
        session.add_all([user, team, other_team])
        await session.flush()
        session.add_all(
            [
                TeamMembership(team_id=team.id, user_id=user.id, role="owner"),
                UserSession(
                    token_hash=hashlib.sha256(raw_session.encode()).hexdigest(),
                    user_id=user.id,
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                ),
            ]
        )
        team_id = str(team.id)
        other_team_id = str(other_team.id)
        await session.commit()

    class FakeGitHubClient:
        accessible = True

        async def exchange_user_code(self, code: str) -> str:
            assert code == "valid-code"
            return "temporary-user-token"

        async def verify_user_installation(self, user_token: str, installation_id: int):
            assert user_token == "temporary-user-token"
            if installation_id != 987:
                raise GitHubApiError(404)
            return {
                "id": installation_id,
                "app_id": 456,
                "account": {"login": "sample-org", "type": "Organization"},
            }

        async def list_installation_repositories(self, installation_id: int):
            assert installation_id == 987
            return (
                [
                    {
                        "id": 123456,
                        "full_name": "sample-org/existing-repo",
                        "default_branch": "main",
                    }
                ]
                if self.accessible
                else []
            )

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setattr(
        github_routes,
        "get_settings",
        lambda: Settings(
            github_app_id="456",
            github_app_slug="agentboard-test",
            github_client_id="test-client",
            github_client_secret="test-secret",
            github_app_private_key="fake-key",
            github_callback_uri="http://localhost:8000/api/v1/github/app/callback",
            web_origin="http://localhost:3000",
        ),
    )
    monkeypatch.setattr(github_routes, "_github_client", FakeGitHubClient)
    transport = httpx2.ASGITransport(app=app)
    try:
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("agentboard_session", raw_session)
            install = await client.get(
                f"/api/v1/teams/{team_id}/github/install", follow_redirects=False
            )
            assert install.status_code == 302
            assert (
                "github.com/apps/agentboard-test/installations/new" in install.headers["location"]
            )
            state = parse_qs(urlparse(install.headers["location"]).query)["state"][0]
            unverified_install = await client.get(
                f"/api/v1/github/app/callback?code=valid-code&state={state}&installation_id=988",
                follow_redirects=False,
            )
            assert unverified_install.status_code == 400
            old_state = parse_qs(urlparse(install.headers["location"]).query)["state"][0]
            invalid_state = await client.get(
                "/api/v1/github/app/callback?code=valid-code&state=wrong&installation_id=987",
                follow_redirects=False,
            )
            assert invalid_state.status_code == 400
            install = await client.get(
                f"/api/v1/teams/{team_id}/github/install", follow_redirects=False
            )
            pending_state = parse_qs(urlparse(install.headers["location"]).query)["state"][0]
            pending = await client.get(
                f"/api/v1/github/app/callback?state={pending_state}&setup_action=request",
                follow_redirects=False,
            )
            assert pending.status_code == 409
            install = await client.get(
                f"/api/v1/teams/{team_id}/github/install", follow_redirects=False
            )
            state = parse_qs(urlparse(install.headers["location"]).query)["state"][0]

            callback = await client.get(
                f"/api/v1/github/app/callback?code=valid-code&state={state}&installation_id=987",
                follow_redirects=False,
            )
            assert callback.status_code == 303
            replayed_callback = await client.get(
                f"/api/v1/github/app/callback?code=valid-code&state={state}&installation_id=987",
                follow_redirects=False,
            )
            assert replayed_callback.status_code == 400
            assert old_state != state

            repositories = await client.get(f"/api/v1/teams/{team_id}/github/repositories")
            assert repositories.status_code == 200
            assert repositories.json()[0]["fullName"] == "sample-org/existing-repo"
            cross_team = await client.get(f"/api/v1/teams/{other_team_id}/github/repositories")
            assert cross_team.status_code == 403

            linked = await client.post(
                f"/api/v1/teams/{team_id}/github/repositories/123456/link",
                headers={"Origin": "http://localhost:3000"},
            )
            assert linked.status_code == 201
            assert linked.json()["status"] == "connected"
            project_id = linked.json()["projectId"]

            status_response = await client.get(f"/api/v1/projects/{project_id}/repository")
            assert status_response.status_code == 200
            assert status_response.json()["fullName"] == "sample-org/existing-repo"

            duplicate = await client.post(
                f"/api/v1/teams/{team_id}/github/repositories/123456/link",
                headers={"Origin": "http://localhost:3000"},
            )
            assert duplicate.status_code == 409
            FakeGitHubClient.accessible = False
            revoked = await client.get(f"/api/v1/projects/{project_id}/repository")
            assert revoked.status_code == 200
            assert revoked.json()["status"] == "access_revoked"
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_task_pull_request_creation_is_project_scoped_and_idempotent(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        owner = User(issuer="https://id.example", subject="pr-owner")
        outsider = User(issuer="https://id.example", subject="pr-outsider")
        team = Team(name="PR team")
        session.add_all([owner, outsider, team])
        await session.flush()
        project = Project(
            team_id=team.id,
            name="Existing repository",
            github_repository_id=123,
            github_full_name="sample-org/existing-repo",
            github_default_branch="main",
            github_status="connected",
        )
        session.add(project)
        await session.flush()
        session.add_all(
            [
                TeamMembership(team_id=team.id, user_id=owner.id, role="owner"),
                ProjectMembership(project_id=project.id, user_id=owner.id),
                GitHubInstallation(
                    team_id=team.id,
                    installation_id=987,
                    account_login="sample-org",
                    account_type="Organization",
                    status="connected",
                    created_by=owner.id,
                ),
            ]
        )
        task = Task(
            project_id=project.id,
            title="Implement task",
            goal="Build the feature",
            acceptance_criteria="Feature works",
            owner_id=owner.id,
            status="InProgress",
            revision=7,
            created_by=owner.id,
        )
        session.add(task)
        await session.commit()

        class FakeGitHubClient:
            calls = 0

            async def create_pull_request(
                self,
                installation_id: int,
                repository: str,
                head_branch: str,
                base_branch: str,
                title: str,
                body: str,
            ):
                self.calls += 1
                assert installation_id == 987
                assert repository == "sample-org/existing-repo"
                assert head_branch == "agentboard/task-123"
                assert base_branch == "main"
                assert title == "Implement task"
                return {
                    "number": 42,
                    "html_url": "https://github.com/sample-org/existing-repo/pull/42",
                    "title": title,
                    "state": "open",
                    "head": {"ref": head_branch},
                    "base": {"ref": base_branch},
                }

        fake = FakeGitHubClient()
        monkeypatch.setattr(github_routes, "_github_client", lambda: fake)
        body = github_routes.PullRequestCreate(
            taskRevision=7,
            headBranch="agentboard/task-123",
            title="Implement task",
            body="Changes for review",
        )
        first = await github_routes.create_task_pull_request(
            project.id, task.id, body, owner, session
        )
        second = await github_routes.create_task_pull_request(
            project.id, task.id, body, owner, session
        )
        assert first.number == second.number == 42
        assert fake.calls == 2
        pr_events = list(
            await session.scalars(
                select(ActivityEvent).where(
                    ActivityEvent.task_id == task.id,
                    ActivityEvent.event_type == "task.pull_request_created",
                )
            )
        )
        assert len(pr_events) == 1
        assert pr_events[0].payload["url"].endswith("/pull/42")

        with pytest.raises(HTTPException) as invalid_branch:
            await github_routes.create_task_pull_request(
                project.id,
                task.id,
                body.model_copy(update={"headBranch": "../main"}),
                owner,
                session,
            )
        assert invalid_branch.value.status_code == 422
        with pytest.raises(HTTPException) as not_member:
            await github_routes.create_task_pull_request(
                project.id, task.id, body, outsider, session
            )
        assert not_member.value.status_code == 403
    await engine.dispose()
