"""Initial schema with all 14 tables for the operations platform.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2027-01-01 00:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

_TABLE_KW = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


def upgrade() -> None:
    op.create_table(
        "locations",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.UniqueConstraint("code", name="uq_locations_code"),
        **_TABLE_KW,
    )

    op.create_table(
        "operators",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("email", sa.String(190), nullable=False),
        sa.Column("webhook_target", sa.String(255), nullable=True),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.UniqueConstraint("email", name="uq_operators_email"),
        **_TABLE_KW,
    )

    op.create_table(
        "operator_locations",
        sa.Column("operator_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("location_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name="fk_op_loc_operator"),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], name="fk_op_loc_location"),
        sa.PrimaryKeyConstraint("operator_id", "location_id"),
        **_TABLE_KW,
    )
    op.create_index("idx_operator_locations_location", "operator_locations", ["location_id"])

    op.create_table(
        "devices",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("location_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("device_type", sa.String(64), nullable=False),
        sa.Column("api_key_hash", mysql.CHAR(64), nullable=False),
        sa.Column(
            "status",
            sa.Enum("unknown", "online", "offline", name="device_status_enum"),
            nullable=False,
            server_default="unknown",
        ),
        sa.Column("last_seen_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_event_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_payload", sa.JSON(), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], name="fk_devices_location"),
        sa.UniqueConstraint("api_key_hash", name="uq_devices_api_key_hash"),
        **_TABLE_KW,
    )
    op.create_index("idx_devices_location", "devices", ["location_id"])
    op.create_index("idx_devices_status_seen", "devices", ["status", "last_seen_at"])
    op.create_index("idx_devices_type", "devices", ["device_type"])

    op.create_table(
        "events",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("event_id", mysql.CHAR(36), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=False),
        sa.Column("type", sa.String(64), nullable=False),
        sa.Column("occurred_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("received_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("pending", "done", "dead", name="event_status_enum"),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("attempt_count", mysql.INTEGER(unsigned=True), nullable=False, server_default="0"),
        sa.Column("next_retry_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("processed_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name="fk_events_device"),
        sa.UniqueConstraint("device_id", "event_id", name="uq_events_device_event"),
        **_TABLE_KW,
    )
    op.create_index("idx_events_claim", "events", ["status", "next_retry_at", "id"])
    op.create_index("idx_events_device_occurred", "events", ["device_id", "occurred_at"])
    op.create_index("idx_events_received", "events", ["received_at"])

    op.create_table(
        "rejected_events",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("event_id", sa.String(64), nullable=True),
        sa.Column("raw_payload", sa.JSON(), nullable=True),
        sa.Column("raw_body", sa.Text(), nullable=True),
        sa.Column("is_truncated", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("received_at", mysql.DATETIME(fsp=6), nullable=False),
        **_TABLE_KW,
    )
    op.create_index("idx_rejected_received", "rejected_events", ["received_at"])
    op.create_index("idx_rejected_device", "rejected_events", ["device_id", "received_at"])

    op.create_table(
        "rules",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column(
            "rule_type",
            sa.Enum("threshold", "event_type", "offline", name="rule_type_enum"),
            nullable=False,
        ),
        sa.Column(
            "severity",
            sa.Enum("low", "medium", "high", "critical", name="rule_severity_enum"),
            nullable=False,
            server_default="medium",
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("location_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("device_type", sa.String(64), nullable=True),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("metric_key", sa.String(64), nullable=True),
        sa.Column(
            "operator",
            sa.Enum("gt", "gte", "lt", "lte", "eq", name="rule_operator_enum"),
            nullable=True,
        ),
        sa.Column("threshold_value", sa.Double(), nullable=True),
        sa.Column("event_type", sa.String(64), nullable=True),
        sa.Column("offline_after_seconds", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], name="fk_rules_location"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name="fk_rules_device"),
        **_TABLE_KW,
    )
    op.create_index("idx_rules_enabled_type", "rules", ["enabled", "rule_type"])
    op.create_index("idx_rules_target", "rules", ["location_id", "device_type", "device_id"])

    op.create_table(
        "incidents",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("rule_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=False),
        sa.Column(
            "status",
            sa.Enum("open", "acknowledged", "resolved", name="incident_status_enum"),
            nullable=False,
            server_default="open",
        ),
        sa.Column(
            "severity",
            sa.Enum("low", "medium", "high", "critical", name="incident_severity_enum"),
            nullable=False,
        ),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("summary", sa.String(500), nullable=False),
        sa.Column("open_key", sa.String(128), nullable=True),
        sa.Column("occurrence_count", mysql.INTEGER(unsigned=True), nullable=False, server_default="1"),
        sa.Column("first_event_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_event_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("silence_started_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("opened_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("acknowledged_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("acknowledged_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("resolved_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("resolved_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("recovered_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["rule_id"], ["rules.id"], name="fk_incidents_rule"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name="fk_incidents_device"),
        sa.ForeignKeyConstraint(["acknowledged_by"], ["operators.id"], name="fk_incidents_ack_operator"),
        sa.ForeignKeyConstraint(["resolved_by"], ["operators.id"], name="fk_incidents_res_operator"),
        sa.UniqueConstraint("open_key", name="uq_incidents_open_key"),
        **_TABLE_KW,
    )
    op.create_index("idx_incidents_status_opened", "incidents", ["status", "opened_at"])
    op.create_index(
        "idx_incidents_rule_device_resolved", "incidents", ["rule_id", "device_id", "resolved_at"]
    )
    op.create_index("idx_incidents_device", "incidents", ["device_id", "opened_at"])

    op.create_table(
        "incident_events",
        sa.Column("incident_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("event_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "link_reason",
            sa.Enum("opened", "repeat", "late_event", name="incident_event_link_reason_enum"),
            nullable=False,
        ),
        sa.Column("linked_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["incident_id"], ["incidents.id"], name="fk_inc_evt_incident"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_inc_evt_event"),
        sa.PrimaryKeyConstraint("incident_id", "event_id"),
        **_TABLE_KW,
    )
    op.create_index("idx_incident_events_event", "incident_events", ["event_id"])

    op.create_table(
        "rule_evaluations",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("event_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("rule_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=False),
        sa.Column("incident_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "outcome",
            sa.Enum("matched", "not_matched", "suppressed", name="rule_eval_outcome_enum"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("evaluated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_rule_eval_event"),
        sa.ForeignKeyConstraint(["rule_id"], ["rules.id"], name="fk_rule_eval_rule"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name="fk_rule_eval_device"),
        sa.ForeignKeyConstraint(["incident_id"], ["incidents.id"], name="fk_rule_eval_incident"),
        sa.UniqueConstraint("event_id", "rule_id", name="uq_rule_eval_event_rule"),
        **_TABLE_KW,
    )
    op.create_index(
        "idx_rule_eval_rule_device_time", "rule_evaluations", ["rule_id", "device_id", "evaluated_at"]
    )
    op.create_index("idx_rule_eval_incident", "rule_evaluations", ["incident_id"])

    op.create_table(
        "notifications",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("incident_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("operator_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False, server_default="webhook"),
        sa.Column("destination", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("pending", "sending", "sent", "failed", "dead", name="notification_status_enum"),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("attempt_count", mysql.INTEGER(unsigned=True), nullable=False, server_default="0"),
        sa.Column("next_retry_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("locked_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("locked_by", sa.String(64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("sent_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["incident_id"], ["incidents.id"], name="fk_notif_incident"),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name="fk_notif_operator"),
        sa.UniqueConstraint("incident_id", "operator_id", name="uq_notif_incident_operator"),
        sa.UniqueConstraint("idempotency_key", name="uq_notif_idempotency_key"),
        **_TABLE_KW,
    )
    op.create_index("idx_notif_dispatch", "notifications", ["status", "next_retry_at"])
    op.create_index("idx_notif_locked", "notifications", ["status", "locked_at"])

    op.create_table(
        "change_feed",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        **_TABLE_KW,
    )
    op.create_index("idx_change_feed_created", "change_feed", ["created_at"])

    op.create_table(
        "activity_log",
        sa.Column("id", mysql.BIGINT(unsigned=True), primary_key=True, autoincrement=True),
        sa.Column(
            "category",
            sa.Enum("device", "incident", "rule", "notification", name="activity_category_enum"),
            nullable=False,
        ),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column(
            "actor_type",
            sa.Enum("system", "operator", "device", name="activity_actor_type_enum"),
            nullable=False,
            server_default="system",
        ),
        sa.Column("actor_id", sa.String(64), nullable=True),
        sa.Column("summary", sa.String(500), nullable=False),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        **_TABLE_KW,
    )
    op.create_index("idx_activity_created", "activity_log", ["created_at"])
    op.create_index("idx_activity_category_created", "activity_log", ["category", "created_at"])

    op.create_table(
        "heartbeats",
        sa.Column("component", sa.String(64), nullable=False),
        sa.Column("instance_id", sa.String(64), nullable=False),
        sa.Column(
            "status",
            sa.Enum("up", "degraded", "down", name="heartbeat_status_enum"),
            nullable=False,
            server_default="up",
        ),
        sa.Column("last_heartbeat_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("uptime_since", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("component", "instance_id"),
        **_TABLE_KW,
    )
    op.create_index("idx_heartbeats_component_last", "heartbeats", ["component", "last_heartbeat_at"])


def downgrade() -> None:
    op.drop_table("heartbeats")
    op.drop_table("activity_log")
    op.drop_table("change_feed")
    op.drop_table("notifications")
    op.drop_table("rule_evaluations")
    op.drop_table("incident_events")
    op.drop_table("incidents")
    op.drop_table("rules")
    op.drop_table("rejected_events")
    op.drop_table("events")
    op.drop_table("devices")
    op.drop_table("operator_locations")
    op.drop_table("operators")
    op.drop_table("locations")
