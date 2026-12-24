from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt

from app.core.config import Settings

GITHUB_API_VERSION = "2026-03-10"


class GitHubApiError(Exception):
    def __init__(self, status_code: int, message: str = "GitHub request failed") -> None:
        self.status_code = status_code
        super().__init__(message)


class GitHubAppClient:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        self.transport = transport

    def _required(self) -> tuple[str, str, str, str]:
        settings = self.settings
        if not all(
            (
                settings.github_app_id,
                settings.github_client_id,
                settings.github_client_secret,
                settings.github_app_private_key,
            )
        ):
            raise RuntimeError("GitHub App credentials are not configured")
        private_key = settings.github_app_private_key.replace("\\n", "\n")
        return (
            settings.github_app_id,
            settings.github_client_id,
            settings.github_client_secret,
            private_key,
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        token: str | None = None,
        json: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        accept: str = "application/vnd.github+json",
    ) -> Any:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "AgentBoard/0.1",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15) as client:
                response = await client.request(method, url, headers=headers, json=json, data=data)
        except httpx.HTTPError as exc:
            raise GitHubApiError(503, "GitHub is temporarily unavailable") from exc
        if not response.is_success:
            raise GitHubApiError(response.status_code)
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise GitHubApiError(502, "GitHub returned invalid JSON") from exc

    def _app_jwt(self) -> str:
        app_id, _, _, private_key = self._required()
        now = datetime.now(UTC)
        try:
            return jwt.encode(
                {
                    "iat": int((now - timedelta(seconds=60)).timestamp()),
                    "exp": int((now + timedelta(minutes=8)).timestamp()),
                    "iss": app_id,
                },
                private_key,
                algorithm="RS256",
            )
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise RuntimeError("GitHub App private key is invalid") from exc

    async def exchange_user_code(self, code: str) -> str:
        _, client_id, client_secret, _ = self._required()
        response = await self._request(
            "POST",
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": self.settings.github_callback_uri,
            },
            accept="application/json",
        )
        access_token = response.get("access_token")
        if not isinstance(access_token, str):
            raise GitHubApiError(400, "GitHub did not return a user access token")
        return access_token

    async def verify_user_installation(
        self, user_token: str, installation_id: int
    ) -> dict[str, Any]:
        installation = await self._request(
            "GET",
            f"{self.settings.github_api_base}/user/installations/{installation_id}",
            token=user_token,
        )
        expected_app_id, _, _, _ = self._required()
        if int(installation.get("id", -1)) != installation_id:
            raise GitHubApiError(404, "GitHub installation is not associated with this user")
        if str(installation.get("app_id", "")) != expected_app_id:
            raise GitHubApiError(403, "GitHub installation belongs to a different app")
        return installation

    async def create_installation_token(
        self, installation_id: int, *, pull_requests_write: bool = False
    ) -> str:
        app_jwt = self._app_jwt()
        permissions = {"metadata": "read"}
        if pull_requests_write:
            permissions["pull_requests"] = "write"
        token_data = await self._request(
            "POST",
            f"{self.settings.github_api_base}/app/installations/{installation_id}/access_tokens",
            token=app_jwt,
            json={"permissions": permissions},
        )
        access_token = token_data.get("token")
        if not isinstance(access_token, str):
            raise GitHubApiError(502, "GitHub did not return an installation token")
        return access_token

    async def _find_pull_request(
        self,
        repository: str,
        head_branch: str,
        base_branch: str,
        token: str,
    ) -> dict[str, Any] | None:
        owner = repository.split("/", 1)[0]
        query = urlencode(
            {"state": "all", "head": f"{owner}:{head_branch}", "base": base_branch, "per_page": 100}
        )
        result = await self._request(
            "GET",
            f"{self.settings.github_api_base}/repos/{quote(repository, safe='/')}/pulls?{query}",
            token=token,
        )
        if not isinstance(result, list):
            raise GitHubApiError(502, "GitHub returned invalid pull request metadata")
        for pull_request in result:
            if (
                isinstance(pull_request, dict)
                and (pull_request.get("head") or {}).get("ref") == head_branch
                and (pull_request.get("base") or {}).get("ref") == base_branch
            ):
                return pull_request
        return None

    async def create_pull_request(
        self,
        installation_id: int,
        repository: str,
        head_branch: str,
        base_branch: str,
        title: str,
        body: str,
    ) -> dict[str, Any]:
        token = await self.create_installation_token(
            installation_id, pull_requests_write=True
        )
        existing = await self._find_pull_request(repository, head_branch, base_branch, token)
        if existing is not None:
            return existing

        repository_path = (
            f"{self.settings.github_api_base}/repos/{quote(repository, safe='/')}/pulls"
        )
        try:
            created = await self._request(
                "POST",
                repository_path,
                token=token,
                json={"head": head_branch, "base": base_branch, "title": title, "body": body},
            )
        except GitHubApiError as exc:
            if exc.status_code != 422:
                raise
            # A concurrent retry can race after the initial lookup and create the PR first.
            existing = await self._find_pull_request(repository, head_branch, base_branch, token)
            if existing is not None:
                return existing
            raise
        if not isinstance(created, dict):
            raise GitHubApiError(502, "GitHub returned invalid pull request metadata")
        return created

    async def list_installation_repositories(self, installation_id: int) -> list[dict[str, Any]]:
        token = await self.create_installation_token(installation_id)
        repositories: list[dict[str, Any]] = []
        page = 1
        while True:
            response = await self._request(
                "GET",
                f"{self.settings.github_api_base}/installation/repositories?per_page=100&page={page}",
                token=token,
            )
            repositories.extend(response.get("repositories", []))
            if len(repositories) >= int(response.get("total_count", len(repositories))):
                return repositories
            if not response.get("repositories") or page >= 100:
                raise GitHubApiError(502, "GitHub repository pagination did not complete")
            page += 1
