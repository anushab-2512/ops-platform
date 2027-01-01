"""SQLAlchemy 2 engine and session factory configured for MySQL 8."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings, get_settings

_RETRYABLE_LOCK_ERRNOS = frozenset({1205, 1213})  # lock wait timeout, deadlock


def get_mysql_errno(exc: BaseException) -> int | None:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ())
    if args and isinstance(args[0], int):
        return args[0]
    return None


def is_retryable_db_lock_error(exc: BaseException) -> bool:
    """Return True for MySQL deadlock (1213) or lock wait timeout (1205)."""
    return isinstance(exc, OperationalError) and get_mysql_errno(exc) in _RETRYABLE_LOCK_ERRNOS


def build_engine(database_url: str, settings: Settings | None = None) -> Engine:
    cfg = settings or get_settings()
    connect_args: dict[str, object] = {}
    if database_url.startswith("mysql"):
        connect_args["connect_timeout"] = cfg.db_connect_timeout_seconds

    engine = create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_recycle=cfg.db_pool_recycle_seconds,
        isolation_level="READ COMMITTED",
        future=True,
        connect_args=connect_args,
    )

    if database_url.startswith("mysql"):

        @event.listens_for(engine, "connect")
        def _set_utc_timezone(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("SET time_zone = '+00:00'")
            finally:
                cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = build_engine(settings.database_url, settings)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = create_session_factory(get_engine())
    return _session_factory


def reset_engine() -> None:
    """Dispose the cached engine (useful in tests and reconfiguration)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


def get_db() -> Generator[Session, None, None]:
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()


def check_db_ready(engine: Engine | None = None) -> bool:
    """Return True if the database responds to a lightweight ping query."""
    target = engine or get_engine()
    with target.connect() as conn:
        result = conn.execute(text("SELECT 1"))
        return result.scalar() == 1
