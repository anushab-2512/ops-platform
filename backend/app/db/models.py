"""SQLAlchemy 2 ORM models for the 14 MySQL 8 tables.

Conventions:
- InnoDB engine, utf8mb4 charset, READ COMMITTED isolation.
- All timestamps are stored in UTC as DATETIME(6) and returned UTC-aware.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME as MYSQL_DATETIME, INTEGER
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


MYSQL_TABLE_ARGS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


def utc_now() -> datetime:
    """Return the current UTC timestamp (timezone-aware)."""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator[datetime]):
    """Stores naive UTC in MySQL DATETIME(6) and returns UTC-aware datetimes."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "mysql":
            return dialect.type_descriptor(MYSQL_DATETIME(fsp=6))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return value.replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    pass


class Location(Base):
    __tablename__ = "locations"
    __table_args__ = (MYSQL_TABLE_ARGS,)

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class Operator(Base):
    __tablename__ = "operators"
    __table_args__ = (MYSQL_TABLE_ARGS,)

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str] = mapped_column(String(190), nullable=False, unique=True)
    webhook_target: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Nullable for local mode (no login screen). Required for production auth.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class OperatorLocation(Base):
    __tablename__ = "operator_locations"
    __table_args__ = (
        Index("idx_operator_locations_location", "location_id"),
        MYSQL_TABLE_ARGS,
    )

    operator_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("operators.id", name="fk_op_loc_operator"),
        primary_key=True,
    )
    location_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("locations.id", name="fk_op_loc_location"),
        primary_key=True,
    )


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        Index("idx_devices_location", "location_id"),
        Index("idx_devices_status_seen", "status", "last_seen_at"),
        Index("idx_devices_type", "device_type"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    location_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("locations.id", name="fk_devices_location"),
        nullable=False,
    )
    device_type: Mapped[str] = mapped_column(String(64), nullable=False)
    api_key_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        Enum("unknown", "online", "offline", name="device_status_enum"),
        nullable=False,
        default="unknown",
    )
    # Server receive timestamp (updated at ingestion, drives offline checks).
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Device event timestamp (guards against older events overwriting newer status).
    last_event_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("device_id", "event_id", name="uq_events_device_event"),
        Index("idx_events_claim", "status", "next_retry_at", "id"),
        Index("idx_events_device_occurred", "device_id", "occurred_at"),
        Index("idx_events_received", "received_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(CHAR(36), nullable=False)
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.id", name="fk_events_device"),
        nullable=False,
    )
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    # Claim, processing, and marking 'done' happen in one transaction, so rows do not
    # stay stuck in an intermediate 'processing' state across crashes.
    status: Mapped[str] = mapped_column(
        Enum("pending", "done", "dead", name="event_status_enum"),
        nullable=False,
        default="pending",
    )
    attempt_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class RejectedEvent(Base):
    __tablename__ = "rejected_events"
    __table_args__ = (
        Index("idx_rejected_received", "received_at"),
        Index("idx_rejected_device", "device_id", "received_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    # Intentionally no FK so unknown device IDs (when authenticated) can still be logged.
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Only populated for authenticated devices and bounded by MAX_REJECTED_PAYLOAD_BYTES.
    raw_payload: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSON, nullable=True)
    raw_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class Rule(Base):
    __tablename__ = "rules"
    __table_args__ = (
        Index("idx_rules_enabled_type", "enabled", "rule_type"),
        Index("idx_rules_target", "location_id", "device_type", "device_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    rule_type: Mapped[str] = mapped_column(
        Enum("threshold", "event_type", "offline", name="rule_type_enum"),
        nullable=False,
    )
    severity: Mapped[str] = mapped_column(
        Enum("low", "medium", "high", "critical", name="rule_severity_enum"),
        nullable=False,
        default="medium",
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Optional targeting filters (NULL = match all).
    location_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("locations.id", name="fk_rules_location"),
        nullable=True,
    )
    device_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    device_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("devices.id", name="fk_rules_device"),
        nullable=True,
    )

    # Condition fields based on rule_type.
    metric_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    operator: Mapped[str | None] = mapped_column(
        Enum("gt", "gte", "lt", "lte", "eq", name="rule_operator_enum"),
        nullable=True,
    )
    threshold_value: Mapped[float | None] = mapped_column(Double, nullable=True)
    event_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    offline_after_seconds: Mapped[int | None] = mapped_column(INTEGER(unsigned=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        Index("idx_incidents_status_opened", "status", "opened_at"),
        Index("idx_incidents_rule_device_resolved", "rule_id", "device_id", "resolved_at"),
        Index("idx_incidents_device", "device_id", "opened_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("rules.id", name="fk_incidents_rule"),
        nullable=False,
    )
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.id", name="fk_incidents_device"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        Enum("open", "acknowledged", "resolved", name="incident_status_enum"),
        nullable=False,
        default="open",
    )
    severity: Mapped[str] = mapped_column(
        Enum("low", "medium", "high", "critical", name="incident_severity_enum"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    # "{rule_id}:{device_id}" while open/acknowledged; cleared to NULL on resolve.
    # MySQL allows multiple NULLs in UNIQUE, enforcing at most one unresolved incident.
    open_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    occurrence_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, default=1)
    first_event_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_event_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # For offline incidents: COALESCE(device.last_seen_at, device.created_at) at open time.
    # Ensures at most one offline incident per silence period even after resolution.
    silence_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    acknowledged_by: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("operators.id", name="fk_incidents_ack_operator"),
        nullable=True,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("operators.id", name="fk_incidents_res_operator"),
        nullable=True,
    )
    recovered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    __table_args__ = (
        Index("idx_incident_events_event", "event_id"),
        MYSQL_TABLE_ARGS,
    )

    incident_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("incidents.id", name="fk_inc_evt_incident"),
        primary_key=True,
    )
    event_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("events.id", name="fk_inc_evt_event"),
        primary_key=True,
    )
    link_reason: Mapped[str] = mapped_column(
        Enum("opened", "repeat", "late_event", name="incident_event_link_reason_enum"),
        nullable=False,
    )
    linked_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class RuleEvaluation(Base):
    __tablename__ = "rule_evaluations"
    __table_args__ = (
        UniqueConstraint("event_id", "rule_id", name="uq_rule_eval_event_rule"),
        Index("idx_rule_eval_rule_device_time", "rule_id", "device_id", "evaluated_at"),
        Index("idx_rule_eval_incident", "incident_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    # Nullable for offline checks (timer-driven, no triggering event).
    event_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("events.id", name="fk_rule_eval_event"),
        nullable=True,
    )
    rule_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("rules.id", name="fk_rule_eval_rule"),
        nullable=False,
    )
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.id", name="fk_rule_eval_device"),
        nullable=False,
    )
    incident_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("incidents.id", name="fk_rule_eval_incident"),
        nullable=True,
    )
    outcome: Mapped[str] = mapped_column(
        Enum("matched", "not_matched", "suppressed", name="rule_eval_outcome_enum"),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("incident_id", "operator_id", name="uq_notif_incident_operator"),
        Index("idx_notif_dispatch", "status", "next_retry_at"),
        Index("idx_notif_locked", "status", "locked_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("incidents.id", name="fk_notif_incident"),
        nullable=False,
    )
    operator_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True),
        ForeignKey("operators.id", name="fk_notif_operator"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="webhook")
    destination: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("pending", "sending", "sent", "failed", "dead", name="notification_status_enum"),
        nullable=False,
        default="pending",
    )
    attempt_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


class ChangeFeed(Base):
    __tablename__ = "change_feed"
    __table_args__ = (
        Index("idx_change_feed_created", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class ActivityLog(Base):
    __tablename__ = "activity_log"
    __table_args__ = (
        Index("idx_activity_created", "created_at"),
        Index("idx_activity_category_created", "category", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(
        Enum("device", "incident", "rule", "notification", name="activity_category_enum"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_type: Mapped[str] = mapped_column(
        Enum("system", "operator", "device", name="activity_actor_type_enum"),
        nullable=False,
        default="system",
    )
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class Heartbeat(Base):
    __tablename__ = "heartbeats"
    __table_args__ = (
        Index("idx_heartbeats_component_last", "component", "last_heartbeat_at"),
        MYSQL_TABLE_ARGS,
    )

    component: Mapped[str] = mapped_column(String(64), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(
        Enum("up", "degraded", "down", name="heartbeat_status_enum"),
        nullable=False,
        default="up",
    )
    last_heartbeat_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    # Start of current continuous healthy window (reset if gap exceeds HEARTBEAT_STALE_SECONDS).
    uptime_since: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    metadata_: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSON, nullable=True)
