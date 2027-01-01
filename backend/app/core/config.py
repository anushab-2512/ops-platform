"""Environment-driven application configuration."""

from __future__ import annotations

from functools import lru_cache
import os
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_mysql_url(url: str) -> str:
    """Normalize Railway/standard MySQL URLs for SQLAlchemy + PyMySQL.

    Converts ``mysql://`` to ``mysql+pymysql://`` and ensures ``charset=utf8mb4``
    is present without altering percent-encoded characters in credentials.
    """
    raw = url.strip()
    if raw.startswith("mysql://"):
        raw = "mysql+pymysql://" + raw[len("mysql://") :]
    elif raw.startswith("mariadb://"):
        raw = "mysql+pymysql://" + raw[len("mariadb://") :]

    if not raw.startswith("mysql+pymysql://"):
        return raw

    parts = urlsplit(raw)
    query_keys = {k.lower() for k, _ in parse_qsl(parts.query, keep_blank_values=True)}
    if "charset" in query_keys:
        return raw
    new_query = f"{parts.query}&charset=utf8mb4" if parts.query else "charset=utf8mb4"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Environment
    app_env: str = "local"
    log_level: str = "INFO"

    # Database (MySQL 8, InnoDB, READ COMMITTED, UTC)
    database_url: str = (
        "mysql+pymysql://root:password@127.0.0.1:3306/ops_platform?charset=utf8mb4"
    )
    test_database_url: str = (
        "mysql+pymysql://root:password@127.0.0.1:3306/ops_platform_test?charset=utf8mb4"
    )
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_recycle_seconds: int = Field(default=300, ge=0)
    db_connect_timeout_seconds: int = Field(default=5, ge=1)

    # Service addresses
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    notifier_host: str = "127.0.0.1"
    notifier_port: int = Field(default=8001, ge=1, le=65535)
    notifier_url: str = "http://127.0.0.1:8001/notify"
    frontend_api_url: str = "http://127.0.0.1:8000"
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"

    # Single-port hosting & public Basic Auth (disabled by default for local dev)
    serve_frontend: bool = False
    frontend_dist_dir: str = "frontend/dist"
    basic_auth_username: str = ""
    basic_auth_password: str = ""
    notifier_admin_proxy_enabled: bool = False
    notifier_admin_base_url: str = "http://127.0.0.1:8001"

    # Optional deterministic seed device keys for ephemeral containers (unset locally)
    device_keys_json: str = ""
    device_key_seed: str = ""
    simulator_interval_seconds: float = Field(default=2.0, gt=0)

    # Ingestion guardrails
    max_request_bytes: int = Field(default=1_048_576, ge=1024)
    max_batch_size: int = Field(default=100, ge=1)
    max_pending_backlog: int = Field(default=10_000, ge=1)
    backlog_retry_after_seconds: int = Field(default=5, ge=1)
    max_future_skew_seconds: int = Field(default=300, ge=0)
    max_rejected_payload_bytes: int = Field(default=4096, ge=64)

    # Processing & retries
    worker_poll_interval_seconds: float = Field(default=0.5, gt=0)
    event_max_attempts: int = Field(default=5, ge=1)
    event_retry_base_seconds: float = Field(default=2.0, gt=0)

    # Offline detection & heartbeats
    heartbeat_interval_seconds: int = Field(default=5, ge=1)
    heartbeat_stale_seconds: int = Field(default=20, ge=2)
    default_offline_after_seconds: int = Field(default=120, ge=5)
    offline_check_interval_seconds: int = Field(default=5, ge=1)

    # Late event handling
    late_event_window_seconds: int = Field(default=3600, ge=0)

    # Notifications
    notification_max_attempts: int = Field(default=5, ge=1)
    notification_retry_base_seconds: float = Field(default=2.0, gt=0)
    notification_lock_timeout_seconds: int = Field(default=30, ge=1)
    notification_http_timeout_seconds: float = Field(default=5.0, gt=0)

    # SSE change feed
    sse_poll_interval_seconds: float = Field(default=0.5, gt=0)
    sse_overlap_id_window: int = Field(default=50, ge=0)

    @model_validator(mode="before")
    @classmethod
    def _apply_railway_mysql_url(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        updated = dict(data)
        has_db_url = any(
            k.lower() == "database_url" and v not in (None, "") for k, v in updated.items()
        )
        if not has_db_url:
            mysql_url = updated.get("mysql_url") or updated.get("MYSQL_URL") or os.environ.get("MYSQL_URL")
            if mysql_url:
                updated["database_url"] = mysql_url
        return updated

    @field_validator("database_url", mode="after")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        return normalize_mysql_url(value)

    @model_validator(mode="after")
    def _validate_basic_auth_pair(self) -> "Settings":
        has_user = bool(self.basic_auth_username)
        has_pass = bool(self.basic_auth_password)
        if has_user != has_pass:
            raise ValueError(
                "Both BASIC_AUTH_USERNAME and BASIC_AUTH_PASSWORD must be set together."
            )
        return self

    @property
    def basic_auth_enabled(self) -> bool:
        return bool(self.basic_auth_username and self.basic_auth_password)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
