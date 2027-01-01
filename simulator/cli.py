"""CLI to control a running simulator via simulator/buffer/control.json.

Examples:
  python -m simulator.cli normal --device sensor-north-01
  python -m simulator.cli spike --device sensor-north-01
  python -m simulator.cli offline --device sensor-north-01
  python -m simulator.cli reconnect --device sensor-north-01
  python -m simulator.cli duplicate --device sensor-north-01
  python -m simulator.cli burst --device sensor-north-01 --count 15
  python -m simulator.cli malformed --device sensor-north-01
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv

from simulator.buffer import ControlStore
from simulator.client import (
    SimulatorClient,
    load_device_keys,
    make_burst_events,
    make_duplicate_event,
    make_malformed_event,
    make_normal_event,
    make_spike_event,
)

DEFAULT_KEYS_FILE = PROJECT_ROOT / "simulator" / "device_keys.local.json"
DEFAULT_BUFFER_DIR = PROJECT_ROOT / "simulator" / "buffer"


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Control the running device simulator.")
    parser.add_argument(
        "command",
        choices=("normal", "spike", "offline", "reconnect", "duplicate", "burst", "malformed"),
    )
    parser.add_argument(
        "--device",
        action="append",
        help="Target device ID (repeatable). Defaults to all devices in keys file.",
    )
    parser.add_argument("--count", type=int, default=1, help="Event count for spike/burst.")
    parser.add_argument(
        "--send-now",
        action="store_true",
        help="Send immediately from this CLI process instead of queuing for the daemon.",
    )
    parser.add_argument(
        "--api-url",
        default=os.environ.get("FRONTEND_API_URL", "http://127.0.0.1:8000"),
    )
    parser.add_argument(
        "--keys-file",
        type=Path,
        default=Path(os.environ.get("SIMULATOR_KEYS_FILE", str(DEFAULT_KEYS_FILE))),
    )
    parser.add_argument(
        "--buffer-dir",
        type=Path,
        default=Path(os.environ.get("SIMULATOR_BUFFER_DIR", str(DEFAULT_BUFFER_DIR))),
    )
    args = parser.parse_args()

    keys = load_device_keys(args.keys_file)
    targets = args.device or sorted(keys.keys())
    unknown = [d for d in targets if d not in keys]
    if unknown:
        raise SystemExit(f"Unknown device(s): {', '.join(unknown)}")

    control = ControlStore(args.buffer_dir)
    if args.command == "offline":
        control.set_mode(targets, "offline")
        print(f"Set mode=offline for: {', '.join(targets)}")
        return
    if args.command in ("reconnect", "normal"):
        control.set_mode(targets, "normal")
        print(f"Set mode=normal (online) for: {', '.join(targets)}")
        if not args.send_now:
            return

    count = 15 if (args.command == "burst" and args.count == 1) else max(1, args.count)

    if not args.send_now:
        control.enqueue_command(args.command, targets, count=count)
        print(f"Queued command '{args.command}' (count={count}) for: {', '.join(targets)}")
        return

    sim = SimulatorClient(api_url=args.api_url, device_keys=keys, buffer_dir=args.buffer_dir)
    for dev_id in targets:
        buf = sim.devices[dev_id].buffer
        if args.command in ("normal", "reconnect"):
            sim.enqueue(dev_id, [make_normal_event(dev_id)])
        elif args.command == "spike":
            sim.enqueue(dev_id, [make_spike_event(dev_id) for _ in range(count)])
        elif args.command == "duplicate":
            sim.enqueue(dev_id, [make_duplicate_event(buf, dev_id)])
        elif args.command == "burst":
            sim.enqueue(dev_id, make_burst_events(dev_id, count=max(2, count)))
        elif args.command == "malformed":
            sim.enqueue(dev_id, [make_malformed_event(dev_id)])

        res = sim.flush_device(dev_id)
        print(
            f"{dev_id}: status={res.status} accepted={res.accepted} "
            f"duplicate={res.duplicate} rejected={res.rejected} remaining={res.remaining_buffered}"
        )


if __name__ == "__main__":
    main()
