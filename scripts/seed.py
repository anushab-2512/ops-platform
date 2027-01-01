"""Idempotent seed script for local development.

Creates sample locations, operators, assignments, devices, and starter rules.
Generated device API keys are printed once when a device is first created.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select

from backend.app.core.security import (
    generate_api_key,
    hash_api_key,
    resolve_seed_device_keys,
)
from backend.app.db.models import (
    Device,
    Location,
    Operator,
    OperatorLocation,
    Rule,
    utc_now,
)
from backend.app.db.session import get_session_factory


LOCATIONS = [
    {"code": "warehouse-north", "name": "Warehouse North", "timezone": "UTC"},
    {"code": "factory-west", "name": "Factory West", "timezone": "UTC"},
    {"code": "cold-storage-east", "name": "Cold Storage East", "timezone": "UTC"},
]

OPERATORS = [
    {
        "name": "Alice Patel",
        "email": "alice@example.local",
        "webhook_target": "operator:alice",
        "locations": ["warehouse-north", "factory-west"],
    },
    {
        "name": "Bob Chen",
        "email": "bob@example.local",
        "webhook_target": "operator:bob",
        "locations": ["warehouse-north", "cold-storage-east"],
    },
]

DEVICES = [
    {
        "id": "sensor-north-01",
        "name": "North Temp Sensor 01",
        "location_code": "warehouse-north",
        "device_type": "temperature_sensor",
    },
    {
        "id": "sensor-north-02",
        "name": "North Temp Sensor 02",
        "location_code": "warehouse-north",
        "device_type": "temperature_sensor",
    },
    {
        "id": "pump-west-01",
        "name": "West Coolant Pump 01",
        "location_code": "factory-west",
        "device_type": "pump",
    },
    {
        "id": "freezer-east-01",
        "name": "East Freezer Unit 01",
        "location_code": "cold-storage-east",
        "device_type": "freezer",
    },
]

RULES = [
    {
        "name": "High Temperature",
        "description": "Triggers when a reading reports temperature above 75 C.",
        "rule_type": "threshold",
        "severity": "high",
        "metric_key": "temperature",
        "operator": "gt",
        "threshold_value": 75.0,
    },
    {
        "name": "Device Error Event",
        "description": "Triggers when any device emits an event of type 'error'.",
        "rule_type": "event_type",
        "severity": "critical",
        "event_type": "error",
    },
    {
        "name": "Device Silent 2 Minutes",
        "description": "Triggers if a device stops reporting for 120 seconds of API uptime.",
        "rule_type": "offline",
        "severity": "medium",
        "offline_after_seconds": 120,
    },
]


def seed() -> dict[str, str]:
    """Seed the database idempotently. Returns newly generated device API keys."""
    session_factory = get_session_factory()
    created_keys: dict[str, str] = {}
    now = utc_now()

    with session_factory() as session:
        locations_by_code: dict[str, Location] = {}
        for loc_data in LOCATIONS:
            loc = session.scalar(select(Location).where(Location.code == loc_data["code"]))
            if loc is None:
                loc = Location(
                    code=loc_data["code"],
                    name=loc_data["name"],
                    timezone=loc_data["timezone"],
                    created_at=now,
                )
                session.add(loc)
                session.flush()
            locations_by_code[loc.code] = loc

        for op_data in OPERATORS:
            op = session.scalar(select(Operator).where(Operator.email == op_data["email"]))
            if op is None:
                op = Operator(
                    name=op_data["name"],
                    email=op_data["email"],
                    webhook_target=op_data["webhook_target"],
                    is_active=True,
                    created_at=now,
                )
                session.add(op)
                session.flush()

            for loc_code in op_data["locations"]:
                loc = locations_by_code[loc_code]
                exists = session.get(OperatorLocation, (op.id, loc.id))
                if exists is None:
                    session.add(OperatorLocation(operator_id=op.id, location_id=loc.id))

        configured_keys = resolve_seed_device_keys([d["id"] for d in DEVICES])
        for dev_data in DEVICES:
            dev = session.get(Device, dev_data["id"])
            if dev is None:
                if configured_keys is not None and dev_data["id"] in configured_keys:
                    raw_key = configured_keys[dev_data["id"]]
                else:
                    raw_key = generate_api_key()
                dev = Device(
                    id=dev_data["id"],
                    name=dev_data["name"],
                    location_id=locations_by_code[dev_data["location_code"]].id,
                    device_type=dev_data["device_type"],
                    api_key_hash=hash_api_key(raw_key),
                    status="unknown",
                    created_at=now,
                    updated_at=now,
                )
                session.add(dev)
                created_keys[dev.id] = raw_key

        for rule_data in RULES:
            existing_rule = session.scalar(select(Rule).where(Rule.name == rule_data["name"]))
            if existing_rule is None:
                rule = Rule(
                    name=rule_data["name"],
                    description=rule_data.get("description"),
                    rule_type=rule_data["rule_type"],
                    severity=rule_data["severity"],
                    enabled=True,
                    metric_key=rule_data.get("metric_key"),
                    operator=rule_data.get("operator"),
                    threshold_value=rule_data.get("threshold_value"),
                    event_type=rule_data.get("event_type"),
                    offline_after_seconds=rule_data.get("offline_after_seconds"),
                    created_at=now,
                    updated_at=now,
                )
                session.add(rule)

        session.commit()

    return created_keys


def main() -> None:
    keys = seed()
    print("Seed completed successfully.")
    if keys:
        print("\nGenerated device API keys (shown once - save them safely):")
        for device_id, api_key in keys.items():
            print(f"  {device_id}: {api_key}")
    else:
        print("All seed devices already exist; no new API keys generated.")


if __name__ == "__main__":
    main()
