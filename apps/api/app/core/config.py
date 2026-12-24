from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = (
        "postgresql+asyncpg://agentboard_dev:local-dev-only@localhost:5432/agentboard"
    )
    oidc_discovery_url: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_redirect_uri: str = "http://localhost:8000/api/v1/auth/callback"
    oidc_issuer: str | None = None
    session_secret: str = "local-development-session-secret-change-me"
    session_cookie_secure: bool = False
    web_origin: str = "http://localhost:3000"
    github_app_id: str | None = None
    github_app_slug: str | None = None
    github_client_id: str | None = None
    github_client_secret: str | None = None
    github_app_private_key: str | None = None
    github_callback_uri: str = "http://localhost:8000/api/v1/github/app/callback"
    github_api_base: str = "https://api.github.com"
    artifact_bucket: str | None = Field(default=None, validation_alias="AGENTBOARD_ARTIFACT_BUCKET")
    artifact_region: str | None = Field(default=None, validation_alias="AWS_REGION")
    artifact_endpoint: str | None = Field(
        default=None, validation_alias="AGENTBOARD_ARTIFACT_ENDPOINT"
    )
    artifact_server_side_encryption: str | None = Field(
        default="AES256", validation_alias="AGENTBOARD_ARTIFACT_SSE"
    )
    artifact_dir: Path = Field(
        default=Path("/tmp/agentboard-private-artifacts"),
        validation_alias="AGENTBOARD_ARTIFACT_DIR",
    )

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[4] / ".env",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
