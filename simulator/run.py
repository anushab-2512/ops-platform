"""Continuous device simulator daemon controlled via simulator/buffer/control.json.

Run standalone:
  python -m simulator.run
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx
from dotenv import load_dotenv

from backend.app.core.security import resolve_seed_device_keys
from scripts.seed import DEVICES as SEED_DEVICES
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


def _apply_commands(sim: SimulatorClient, control: ControlStore) -> None:
    for cmd in control.pop_commands():
        action = cmd.get("action")
        target_ids = cmd.get("device_ids") or list(sim.devices.keys())
        count = int(cmd.get("count") or 1)
        for dev_id in target_ids:
            if dev_id not in sim.devices:
                logging.warning("Ignoring command '%s' for unknown device '%s'", action, dev_id)
                continue
            buf = sim.devices[dev_id].buffer
            if action == "spike":
                sim.enqueue(dev_id, [make_spike_event(dev_id) for _ in range(max(1, count))])
                logging.info("Queued %d spike event(s) for %s", max(1, count), dev_id)
            elif action == "duplicate":
                ev = make_duplicate_event(buf, dev_id)
                sim.enqueue(dev_id, [ev])
                logging.info("Queued duplicate event %s for %s", ev.get("event_id"), dev_id)
            elif action == "burst":
                evs = make_burst_events(dev_id, count=max(2, count))
                sim.enqueue(dev_id, evs)
                logging.info("Queued burst of %d (out-of-order) events for %s", len(evs), dev_id)
            elif action == "malformed":
                sim.enqueue(dev_id, [make_malformed_event(dev_id)])
                logging.info("Queued malformed event for %s", dev_id)


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format='{"timestamp":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}',
    )

    parser = argparse.ArgumentParser(description="Run the device fleet simulator.")
    parser.add_argument(
        "--api-url",
        default=os.environ.get("SIMULATOR_API_URL")
        or os.environ.get("FRONTEND_API_URL", "http://127.0.0.1:8000"),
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
    parser.add_argument(
        "--interval",
        type=float,
        default=float(os.environ.get("SIMULATOR_INTERVAL_SECONDS", "2.0")),
        help="Seconds between ticks.",
    )
    parser.add_argument("--batch-size", type=int, default=20)
    args = parser.parse_args()

    keys = resolve_seed_device_keys([d["id"] for d in SEED_DEVICES])
    if keys is None:
        keys = load_device_keys(args.keys_file)
    else:
        logging.info("Loaded %d device key(s) from environment configuration", len(keys))
    sim = SimulatorClient(
        api_url=args.api_url,
        device_keys=keys,
        buffer_dir=args.buffer_dir,
        batch_size=args.batch_size,
    )
    control = ControlStore(args.buffer_dir)

    stopping = {"value": False}

    def _stop(_signum, _frame) -> None:
        stopping["value"] = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    logging.info("Simulator started for %d device(s): %s", len(keys), ", ".join(sorted(keys)))
    with httpx.Client(timeout=5.0) as http_client:
        while not stopping["value"]:
            _apply_commands(sim, control)

            for dev_id in sorted(sim.devices):
                mode = control.get_mode(dev_id)
                sim.enqueue(dev_id, [make_normal_event(dev_id)])

                if mode == "offline":
                    logging.info(
                        "Device %s is offline; buffering on disk (queued=%d)",
                        dev_id,
                        sim.devices[dev_id].buffer.count(),
                    )
                    continue

                # Replay buffered events in batches while online (respecting backoff / 429).
                while not stopping["value"]:
                    res = sim.flush_device(dev_id, http_client=http_client)
                    if res.status == "ok":
                        logging.info(
                            "Flushed %s: accepted=%d duplicate=%d rejected=%d remaining=%d",
                            dev_id,
                            res.accepted,
                            res.duplicate,
                            res.rejected,
                            res.remaining_buffered,
                        )
                        if res.remaining_buffered == 0:
                            break
                        continue
                    break

            deadline = time.monotonic() + args.interval
            poll_sleep = 0.2 if args.interval <= 5.0 else 1.0
            while not stopping["value"] and time.monotonic() < deadline:
                _apply_commands(sim, control)
                time.sleep(poll_sleep)

    logging.info("Simulator stopped")


if __name__ == "__main__":
    main()
