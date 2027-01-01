"""Regenerate device API keys and save local keys for the simulator.

Usage:
  python scripts/rotate_device_keys.py --device sensor-north-01
  python scripts/rotate_device_keys.py --seed-devices
  python scripts/rotate_device_keys.py --device sensor-north-01 --output simulator/device_keys.local.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import ActivityLog, Device, utc_now
from backend.app.db.session import get_session_factory
from scripts.seed import DEVICES as SEED_DEVICES

DEFAULT_OUTPUT = PROJECT_ROOT / "simulator" / "device_keys.local.json"


def _load_existing(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def rotate_keys(device_ids: list[str], output_path: Path) -> dict[str, str]:
    factory = get_session_factory()
    rotated: dict[str, str] = {}
    now = utc_now()

    with factory() as session:
        for device_id in device_ids:
            device = session.get(Device, device_id)
            if device is None:
                raise SystemExit(f"Device '{device_id}' not found in database.")
            new_key = generate_api_key()
            device.api_key_hash = hash_api_key(new_key)
            device.updated_at = now
            session.add(
                ActivityLog(
                    category="device",
                    action="device.key_rotated",
                    entity_type="device",
                    entity_id=device.id,
                    device_id=device.id,
                    actor_type="operator",
                    actor_id=None,
                    summary=f"Rotated API key for device '{device.id}'.",
                    details=None,
                    created_at=now,
                )
            )
            rotated[device.id] = new_key
        session.commit()

    merged = _load_existing(output_path)
    merged.update(rotated)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return rotated


def main() -> None:
    parser = argparse.ArgumentParser(description="Regenerate device API keys for local use.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--device", action="append", help="Device ID to regenerate (repeatable).")
    group.add_argument(
        "--seed-devices",
        action="store_true",
        help="Regenerate keys for all seed devices.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Gitignored JSON file to update (default: {DEFAULT_OUTPUT}).",
    )
    args = parser.parse_args()

    target_ids = [d["id"] for d in SEED_DEVICES] if args.seed_devices else args.device
    rotated = rotate_keys(target_ids, args.output)
    print(f"Rotated {len(rotated)} device key(s) and saved to {args.output}")
    for device_id in rotated:
        print(f"  - {device_id}")


if __name__ == "__main__":
    main()
