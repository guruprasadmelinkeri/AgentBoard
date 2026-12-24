from app.core.config import Settings


def test_database_url_can_be_configured_from_environment(monkeypatch) -> None:
    database_url = "postgresql+asyncpg://test:test@localhost:5432/test_db"
    monkeypatch.setenv("DATABASE_URL", database_url)

    settings = Settings(_env_file=None)

    assert settings.database_url == database_url


def test_database_url_has_a_local_development_default() -> None:
    settings = Settings(_env_file=None)

    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert "localhost:5432/agentboard" in settings.database_url


def test_supabase_storage_can_disable_server_side_encryption(monkeypatch) -> None:
    monkeypatch.setenv("AGENTBOARD_ARTIFACT_SSE", "")

    settings = Settings(_env_file=None)

    assert settings.artifact_server_side_encryption == ""
