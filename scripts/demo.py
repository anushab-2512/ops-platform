"""Interactive 5-minute demo script exercising the running ops-platform stack.

Prerequisites:
  1. Services running (e.g., `python scripts/start.py`)
  2. Device keys generated (`python scripts/rotate_device_keys.py --seed-devices`)

Usage:
  python scripts/demo.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx
from dotenv import load_dotenv

from simulator.client import (
    SimulatorClient,
    load_device_keys,
    make_burst_events,
    make_duplicate_event,
    make_malformed_event,
    make_normal_event,
    make_spike_event,
)


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Run a quick end-to-end demo against local services.")
    parser.add_argument("--api-url", default=os.environ.get("FRONTEND_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--notifier-url", default="http://127.0.0.1:8001")
    parser.add_argument("--device", default="sensor-north-01")
    parser.add_argument(
        "--keys-file",
        type=Path,
        default=PROJECT_ROOT / "simulator" / "device_keys.local.json",
    )
    parser.add_argument(
        "--buffer-dir",
        type=Path,
        default=PROJECT_ROOT / "simulator" / "buffer",
    )
    args = parser.parse_args()

    keys = load_device_keys(args.keys_file)
    if args.device not in keys:
        raise SystemExit(f"Device '{args.device}' not found in {args.keys_file}")

    api_url = args.api_url.rstrip("/")
    notifier_url = args.notifier_url.rstrip("/")

    with httpx.Client(timeout=5.0) as client:
        print("1) Checking health...")
        print("   API /health/ready:", client.get(f"{api_url}/health/ready").json())
        print("   Notifier /health :", client.get(f"{notifier_url}/health").json())

        sim = SimulatorClient(
            api_url=api_url,
            device_keys=keys,
            buffer_dir=args.buffer_dir,
            batch_size=20,
        )

        print(f"\n2) Sending normal reading for {args.device}...")
        sim.enqueue(args.device, [make_normal_event(args.device)])
        print("  ", sim.flush_device(args.device, http_client=client))

        print(f"\n3) Sending duplicate replay for {args.device}...")
        dup = make_duplicate_event(sim.devices[args.device].buffer, args.device)
        sim.enqueue(args.device, [dup])
        print("  ", sim.flush_device(args.device, http_client=client))

        print(f"\n4) Sending malformed event for {args.device}...")
        sim.enqueue(args.device, [make_malformed_event(args.device)])
        print("  ", sim.flush_device(args.device, http_client=client))

        print(f"\n5) Sending out-of-order burst (10 events) for {args.device}...")
        sim.enqueue(args.device, make_burst_events(args.device, count=10))
        print("  ", sim.flush_device(args.device, http_client=client))

        print(f"\n6) Sending high-temperature spike for {args.device}...")
        sim.enqueue(args.device, [make_spike_event(args.device)])
        print("  ", sim.flush_device(args.device, http_client=client))

        print("\n7) Waiting 3s for processor and dispatcher...")
        time.sleep(3.0)

        incidents = client.get(f"{api_url}/api/v1/incidents?device_id={args.device}&limit=3").json()
        print("\nRecent incidents:")
        for inc in incidents:
            print(f"   #{inc['id']} [{inc['status']}] {inc['title']} (count={inc['occurrence_count']})")

        notifs = client.get(f"{api_url}/api/v1/notifications?limit=5").json()
        print("\nRecent notifications:")
        for n in notifs:
            print(f"   #{n['id']} inc=#{n['incident_id']} -> {n['destination']} [{n['status']}]")

        evals = client.get(f"{api_url}/api/v1/rules/evaluations?device_id={args.device}&limit=5").json()
        print("\nRecent rule evaluations:")
        for ev in evals:
            print(f"   rule=#{ev['rule_id']} [{ev['outcome']}] {ev['reason']}")

        metrics = client.get(f"{api_url}/metrics").json()
        print("\nMetrics snapshot:")
        print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
