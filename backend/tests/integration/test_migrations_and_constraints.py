"""Integration tests for Alembic migrations and critical MySQL constraints."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import Device, Event, Incident, Location, Rule, utc_now
from backend.tests.conftest import _alembic_config

EXPECTED_TABLES = {
    "locations",
    "operators",
    "operator_locations",
    "devices",
    "events",
    "rejected_events",
    "rules",
    "incidents",
    "incident_events",
    "rule_evaluations",
    "notifications",
    "change_feed",
    "activity_log",
    "heartbeats",
}


def test_migration_round_trip_and_tables(migrated_test_engine, test_database_url: str) -> None:
    cfg = _alembic_config(test_database_url)
    command.downgrade(cfg, "base")
    inspector = inspect(migrated_test_engine)
    assert set(inspector.get_table_names()) - {"alembic_version"} == set()

    command.upgrade(cfg, "head")
    inspector = inspect(migrated_test_engine)
    assert EXPECTED_TABLES.issubset(set(inspector.get_table_names()))

    with migrated_test_engine.connect() as conn:
        isolation = conn.execute(text("SELECT @@transaction_isolation")).scalar()
        tz = conn.execute(text("SELECT @@session.time_zone")).scalar()
    assert isolation == "READ-COMMITTED"
    assert tz == "+00:00"


def test_device_status_enum_has_no_warning(migrated_test_engine) -> None:
    with migrated_test_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'devices' AND COLUMN_NAME = 'status'"
            )
        ).scalar()
    assert row == "enum('unknown','online','offline')"


def test_unique_device_event_constraint(db_session) -> None:
    now = utc_now()
    loc = Location(code="loc-1", name="Loc 1", created_at=now)
    db_session.add(loc)
    db_session.flush()

    dev = Device(
        id="dev-1",
        name="Device 1",
        location_id=loc.id,
        device_type="sensor",
        api_key_hash=hash_api_key(generate_api_key()),
        created_at=now,
        updated_at=now,
    )
    db_session.add(dev)
    db_session.flush()

    eid = str(uuid.uuid4())
    db_session.add(
        Event(
            event_id=eid,
            device_id=dev.id,
            type="reading",
            occurred_at=datetime(2027, 1, 1, 10, 0, 0, 123456, tzinfo=timezone.utc),
            received_at=now,
            payload={"temperature": 22.5},
        )
    )
    db_session.commit()

    # Confirm UTC microsecond round-trip.
    saved = db_session.query(Event).filter_by(device_id=dev.id, event_id=eid).one()
    assert saved.occurred_at.tzinfo == timezone.utc
    assert saved.occurred_at.microsecond == 123456

    # Duplicate (device_id, event_id) must fail.
    db_session.add(
        Event(
            event_id=eid,
            device_id=dev.id,
            type="reading",
            occurred_at=now,
            received_at=now,
            payload={"temperature": 23.0},
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_incident_open_key_uniqueness_and_null_resolved(db_session) -> None:
    now = utc_now()
    loc = Location(code="loc-2", name="Loc 2", created_at=now)
    db_session.add(loc)
    db_session.flush()

    dev = Device(
        id="dev-2",
        name="Device 2",
        location_id=loc.id,
        device_type="sensor",
        api_key_hash=hash_api_key(generate_api_key()),
        created_at=now,
        updated_at=now,
    )
    rule = Rule(
        name="Temp > 80",
        rule_type="threshold",
        severity="high",
        metric_key="temperature",
        operator="gt",
        threshold_value=80.0,
        created_at=now,
        updated_at=now,
    )
    db_session.add_all([dev, rule])
    db_session.flush()

    open_key = f"{rule.id}:{dev.id}"

    # Two resolved incidents (open_key=NULL) are allowed.
    for _ in range(2):
        db_session.add(
            Incident(
                rule_id=rule.id,
                device_id=dev.id,
                status="resolved",
                severity="high",
                title="Resolved temp alert",
                summary="Already resolved",
                open_key=None,
                opened_at=now,
                resolved_at=now,
                updated_at=now,
            )
        )
    db_session.commit()

    # One open incident succeeds.
    db_session.add(
        Incident(
            rule_id=rule.id,
            device_id=dev.id,
            status="open",
            severity="high",
            title="Active temp alert",
            summary="Temp high",
            open_key=open_key,
            opened_at=now,
            updated_at=now,
        )
    )
    db_session.commit()

    # Second unresolved incident for same rule + device must fail.
    db_session.add(
        Incident(
            rule_id=rule.id,
            device_id=dev.id,
            status="acknowledged",
            severity="high",
            title="Duplicate active alert",
            summary="Should fail",
            open_key=open_key,
            opened_at=now,
            updated_at=now,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
