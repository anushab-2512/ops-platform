"""HTTP client and event generators for the simulated device fleet."""

from __future__ import annotations

import json
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from simulator.buffer import DeviceDiskBuffer

logger = logging.getLogger("simulator")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def make_normal_event(device_id: str, occurred_at: datetime | None = None) -> dict[str, Any]:
    ts = occurred_at or utc_now()
    return {
        "event_id": str(uuid.uuid4()),
        "device_id": device_id,
        "type": "reading",
        "occurred_at": ts.isoformat(),
        "payload": {
            "temperature": round(random.uniform(20.0, 26.5), 2),
            "humidity": round(random.uniform(40.0, 58.0), 1),
        },
    }


def make_spike_event(device_id: str, occurred_at: datetime | None = None) -> dict[str, Any]:
    ts = occurred_at or utc_now()
    return {
        "event_id": str(uuid.uuid4()),
        "device_id": device_id,
        "type": "reading",
        "occurred_at": ts.isoformat(),
        "payload": {
            "temperature": round(random.uniform(84.0, 96.0), 2),
            "humidity": round(random.uniform(25.0, 40.0), 1),
            "simulated": "spike",
        },
    }


def make_burst_events(device_id: str, count: int = 15) -> list[dict[str, Any]]:
    """Generate a burst of events including deliberately out-of-order timestamps."""
    now = utc_now()
    events: list[dict[str, Any]] = []
    # Mix past offsets across the last 5 minutes and shuffle to simulate out-of-order arrival.
    offsets = [random.uniform(0.0, 300.0) for _ in range(count)]
    # Guarantee at least two out-of-order timestamps when count >= 2.
    if count >= 2:
        offsets[0] = 5.0
        offsets[1] = 180.0
    for idx, off in enumerate(offsets):
        ts = now - timedelta(seconds=off)
        temp = round(random.uniform(78.0, 88.0), 2) if idx == 0 else round(random.uniform(21.0, 30.0), 2)
        events.append(
            {
                "event_id": str(uuid.uuid4()),
                "device_id": device_id,
                "type": "reading",
                "occurred_at": ts.isoformat(),
                "payload": {"temperature": temp, "burst_index": idx},
            }
        )
    return events


def make_malformed_event(device_id: str) -> dict[str, Any]:
    """Generate an invalid event that the API will reject per-event."""
    return {
        "event_id": "not-a-valid-uuid",
        "device_id": device_id,
        "type": "reading",
        "occurred_at": utc_now().replace(tzinfo=None).isoformat(),
        "payload": {"simulated": "malformed"},
    }


def make_duplicate_event(buffer: DeviceDiskBuffer, device_id: str) -> dict[str, Any]:
    last = buffer.load_last_accepted()
    if last is not None:
        return dict(last)
    # Fallback: create a fresh event, save it, so the caller can duplicate immediately next time.
    ev = make_normal_event(device_id)
    buffer.save_last_accepted(ev)
    return ev


@dataclass
class DeviceFlushResult:
    device_id: str
    sent_count: int = 0
    accepted: int = 0
    duplicate: int = 0
    rejected: int = 0
    status: str = "idle"
    retry_after_seconds: float | None = None
    remaining_buffered: int = 0


@dataclass
class DeviceState:
    device_id: str
    api_key: str
    buffer: DeviceDiskBuffer
    backoff_attempts: int = 0
    next_attempt_at: float = 0.0
    auth_failed: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def load_device_keys(keys_path: Path) -> dict[str, str]:
    path = Path(keys_path)
    if not path.exists():
        raise FileNotFoundError(
            f"Device keys file not found: {path}. "
            "Run 'python scripts/rotate_device_keys.py --seed-devices' first."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError(f"Device keys file {path} must contain a non-empty JSON object.")
    return {str(k): str(v) for k, v in data.items()}


class SimulatorClient:
    """Manages disk-buffered delivery for one or more simulated devices."""

    def __init__(
        self,
        api_url: str,
        device_keys: dict[str, str],
        buffer_dir: Path,
        batch_size: int = 20,
        retry_base_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        http_timeout_seconds: float = 5.0,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.events_endpoint = f"{self.api_url}/api/v1/events"
        self.batch_size = batch_size
        self.retry_base_seconds = retry_base_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.http_timeout_seconds = http_timeout_seconds
        self.devices: dict[str, DeviceState] = {
            dev_id: DeviceState(
                device_id=dev_id,
                api_key=api_key,
                buffer=DeviceDiskBuffer(buffer_dir, dev_id),
            )
            for dev_id, api_key in device_keys.items()
        }

    def enqueue(self, device_id: str, events: list[dict[str, Any]]) -> int:
        state = self.devices[device_id]
        state.buffer.append_many(events)
        return state.buffer.count()

    def _compute_backoff(self, attempts: int) -> float:
        return min(self.retry_base_seconds * (2 ** max(attempts - 1, 0)), self.max_backoff_seconds)

    def flush_device(
        self,
        device_id: str,
        http_client: httpx.Client | None = None,
        now_monotonic: float | None = None,
    ) -> DeviceFlushResult:
        state = self.devices[device_id]
        now_mono = time.monotonic() if now_monotonic is None else now_monotonic

        if state.auth_failed:
            return DeviceFlushResult(
                device_id=device_id,
                status="auth_failed",
                remaining_buffered=state.buffer.count(),
            )

        if now_mono < state.next_attempt_at:
            return DeviceFlushResult(
                device_id=device_id,
                status="backoff",
                retry_after_seconds=round(state.next_attempt_at - now_mono, 2),
                remaining_buffered=state.buffer.count(),
            )

        batch = state.buffer.peek_batch(self.batch_size)
        if not batch:
            return DeviceFlushResult(device_id=device_id, status="idle", remaining_buffered=0)

        headers = {"X-Device-Key": state.api_key, "Content-Type": "application/json"}
        body = {"events": batch}

        try:
            if http_client is not None:
                resp = http_client.post(
                    self.events_endpoint,
                    headers=headers,
                    json=body,
                    timeout=self.http_timeout_seconds,
                )
            else:
                with httpx.Client(timeout=self.http_timeout_seconds) as client:
                    resp = client.post(self.events_endpoint, headers=headers, json=body)
        except httpx.HTTPError as exc:
            state.backoff_attempts += 1
            delay = self._compute_backoff(state.backoff_attempts)
            state.next_attempt_at = now_mono + delay
            logger.warning(
                "API unreachable; keeping %d buffered event(s) for %s, retry in %.1fs: %s",
                state.buffer.count(),
                device_id,
                delay,
                exc,
            )
            return DeviceFlushResult(
                device_id=device_id,
                sent_count=len(batch),
                status="connection_error",
                retry_after_seconds=delay,
                remaining_buffered=state.buffer.count(),
            )

        if resp.status_code == 202:
            data = resp.json()
            state.backoff_attempts = 0
            state.next_attempt_at = 0.0
            indices_to_remove: set[int] = set()
            accepted = 0
            duplicate = 0
            rejected = 0

            for item in data.get("results", []):
                idx = int(item["index"])
                status = item["status"]
                if status == "accepted":
                    accepted += 1
                    indices_to_remove.add(idx)
                    if 0 <= idx < len(batch):
                        state.buffer.save_last_accepted(batch[idx])
                elif status == "duplicate":
                    duplicate += 1
                    indices_to_remove.add(idx)
                elif status == "rejected":
                    rejected += 1
                    reason = item.get("reason") or "rejected by server"
                    ev = batch[idx] if 0 <= idx < len(batch) else {}
                    state.buffer.log_rejected(ev, reason)
                    # Do NOT retry rejected events forever.
                    indices_to_remove.add(idx)
                    logger.warning(
                        "Event rejected and dropped from buffer (device=%s, event_id=%s): %s",
                        device_id,
                        item.get("event_id"),
                        reason,
                    )

            state.buffer.remove_indices(indices_to_remove)
            return DeviceFlushResult(
                device_id=device_id,
                sent_count=len(batch),
                accepted=accepted,
                duplicate=duplicate,
                rejected=rejected,
                status="ok",
                remaining_buffered=state.buffer.count(),
            )

        if resp.status_code == 429:
            raw_retry = resp.headers.get("Retry-After", "5")
            try:
                retry_after = max(0.5, float(raw_retry))
            except ValueError:
                retry_after = 5.0
            state.next_attempt_at = now_mono + retry_after
            logger.warning(
                "Received 429 Too Many Requests for %s; obeying Retry-After=%.1fs (%d buffered)",
                device_id,
                retry_after,
                state.buffer.count(),
            )
            return DeviceFlushResult(
                device_id=device_id,
                sent_count=len(batch),
                status="rate_limited",
                retry_after_seconds=retry_after,
                remaining_buffered=state.buffer.count(),
            )

        if resp.status_code == 503 or resp.status_code >= 500:
            state.backoff_attempts += 1
            delay = self._compute_backoff(state.backoff_attempts)
            state.next_attempt_at = now_mono + delay
            logger.warning(
                "Server returned HTTP %d for %s; keeping buffer (%d) and backing off %.1fs",
                resp.status_code,
                device_id,
                state.buffer.count(),
                delay,
            )
            return DeviceFlushResult(
                device_id=device_id,
                sent_count=len(batch),
                status="server_unavailable",
                retry_after_seconds=delay,
                remaining_buffered=state.buffer.count(),
            )

        if resp.status_code == 401:
            state.auth_failed = True
            logger.error("HTTP 401 Unauthorized for %s; pausing retries (check device key)", device_id)
            return DeviceFlushResult(
                device_id=device_id,
                sent_count=len(batch),
                status="auth_failed",
                remaining_buffered=state.buffer.count(),
            )

        # 400 / 413 etc.: drop batch so invalid payloads are not retried forever.
        for ev in batch:
            state.buffer.log_rejected(ev, f"Batch rejected with HTTP {resp.status_code}: {resp.text[:200]}")
        state.buffer.remove_indices(set(range(len(batch))))
        logger.error(
            "Batch rejected with HTTP %d for %s; dropped %d event(s) from retry buffer",
            resp.status_code,
            device_id,
            len(batch),
        )
        return DeviceFlushResult(
            device_id=device_id,
            sent_count=len(batch),
            rejected=len(batch),
            status="batch_rejected",
            remaining_buffered=state.buffer.count(),
        )
