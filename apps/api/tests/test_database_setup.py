from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.session import get_engine, get_session_factory


def test_engine_uses_async_postgres_without_connecting() -> None:
    get_engine.cache_clear()
    engine = get_engine()

    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.drivername == "postgresql+asyncpg"
        assert engine.pool._pre_ping is True
    finally:
        get_engine.cache_clear()


def test_session_factory_binds_engine_and_disables_expire_on_commit() -> None:
    get_session_factory.cache_clear()
    get_engine.cache_clear()
    factory = get_session_factory()

    try:
        assert factory.kw["bind"] is get_engine()
        assert factory.kw["expire_on_commit"] is False
    finally:
        get_session_factory.cache_clear()
        get_engine.cache_clear()
