"""Shared pytest fixtures backed by a real MySQL test database."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from backend.app.core.config import get_settings
from backend.app.db.session import build_engine, create_session_factory

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _normalize_db_target(url: str) -> tuple[str, int, str]:
    parsed = urlparse(url.replace("mysql+pymysql://", "mysql://", 1))
    host = (parsed.hostname or "127.0.0.1").lower()
    if host == "localhost":
        host = "127.0.0.1"
    port = parsed.port or 3306
    db_name = unquote(parsed.path.lstrip("/")).lower()
    return host, port, db_name


def assert_safe_test_database_url(test_url: str, main_url: str) -> None:
    """Refuse to run destructive test truncations against the main database."""
    test_target = _normalize_db_target(test_url)
    main_target = _normalize_db_target(main_url)
    if not test_target[2]:
        raise RuntimeError(f"TEST_DATABASE_URL is missing a database name: {test_url!r}")
    if test_target == main_target:
        raise RuntimeError(
            "Refusing to run tests: TEST_DATABASE_URL points to the same database "
            f"as DATABASE_URL ({test_target[0]}:{test_target[1]}/{test_target[2]}). "
            "Configure a separate test database before running pytest."
        )


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "backend" / "migrations"))
    # Use attributes so configparser does not treat % in URL-encoded passwords as interpolation.
    cfg.attributes["sqlalchemy_url"] = database_url
    return cfg


@pytest.fixture(scope="session")
def test_database_url() -> str:
    settings = get_settings()
    assert_safe_test_database_url(settings.test_database_url, settings.database_url)
    return settings.test_database_url


@pytest.fixture(scope="session")
def migrated_test_engine(test_database_url: str):
    """Run Alembic migrations on the real MySQL test DB and return an engine."""
    engine = build_engine(test_database_url)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))

    command.upgrade(_alembic_config(test_database_url), "head")
    yield engine
    engine.dispose()


_ALL_TABLES = (
    "heartbeats",
    "activity_log",
    "change_feed",
    "notifications",
    "rule_evaluations",
    "incident_events",
    "incidents",
    "rules",
    "rejected_events",
    "events",
    "devices",
    "operator_locations",
    "operators",
    "locations",
)


def _truncate_all(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in _ALL_TABLES:
            conn.execute(text(f"TRUNCATE TABLE `{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


@pytest.fixture()
def db_session(migrated_test_engine):
    """Provide a clean DB session, truncating all tables before and after each test."""
    _truncate_all(migrated_test_engine)
    factory = create_session_factory(migrated_test_engine)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        _truncate_all(migrated_test_engine)
