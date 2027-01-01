"""Shared pytest fixtures backed by a real MySQL test database."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from backend.app.core.config import get_settings
from backend.app.db.session import build_engine, create_session_factory

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "backend" / "migrations"))
    # Use attributes so configparser does not treat % in URL-encoded passwords as interpolation.
    cfg.attributes["sqlalchemy_url"] = database_url
    return cfg


@pytest.fixture(scope="session")
def test_database_url() -> str:
    return get_settings().test_database_url


@pytest.fixture(scope="session")
def migrated_test_engine(test_database_url: str):
    """Run Alembic migrations on the real MySQL test DB and return an engine."""
    engine = build_engine(test_database_url)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))

    command.upgrade(_alembic_config(test_database_url), "head")
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(migrated_test_engine):
    """Provide a clean DB session, truncating all tables after each test."""
    factory = create_session_factory(migrated_test_engine)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        with migrated_test_engine.begin() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            for table in (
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
            ):
                conn.execute(text(f"TRUNCATE TABLE `{table}`"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
