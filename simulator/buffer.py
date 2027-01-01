"""Atomic disk-backed event buffer and file-based control plane for the simulator."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class DeviceDiskBuffer:
    """Durable per-device JSONL queue surviving process restarts."""

    def __init__(self, buffer_dir: Path, device_id: str) -> None:
        self.buffer_dir = Path(buffer_dir)
        self.device_id = device_id
        self.queue_path = self.buffer_dir / f"{device_id}.jsonl"
        self.last_event_path = self.buffer_dir / f"{device_id}.last_event.json"
        self.rejected_log_path = self.buffer_dir / "rejected.log"
        self.buffer_dir.mkdir(parents=True, exist_ok=True)

    def read_all(self) -> list[dict[str, Any]]:
        if not self.queue_path.exists():
            return []
        events: list[dict[str, Any]] = []
        for line in self.queue_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                self.log_rejected({"raw_line": line[:500]}, "Corrupt local buffer line dropped")
        return events

    def count(self) -> int:
        return len(self.read_all())

    def append_many(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        existing = self.read_all()
        existing.extend(events)
        self.replace_all(existing)

    def peek_batch(self, batch_size: int) -> list[dict[str, Any]]:
        return self.read_all()[:batch_size]

    def remove_indices(self, indices_to_remove: set[int]) -> int:
        if not indices_to_remove:
            return 0
        existing = self.read_all()
        remaining = [ev for idx, ev in enumerate(existing) if idx not in indices_to_remove]
        removed = len(existing) - len(remaining)
        self.replace_all(remaining)
        return removed

    def replace_all(self, events: list[dict[str, Any]]) -> None:
        if not events:
            _atomic_write_text(self.queue_path, "")
            return
        body = "\n".join(json.dumps(ev, ensure_ascii=False) for ev in events) + "\n"
        _atomic_write_text(self.queue_path, body)

    def save_last_accepted(self, event: dict[str, Any]) -> None:
        _atomic_write_text(self.last_event_path, json.dumps(event, ensure_ascii=False) + "\n")

    def load_last_accepted(self) -> dict[str, Any] | None:
        if not self.last_event_path.exists():
            return None
        try:
            data = json.loads(self.last_event_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def log_rejected(self, event: dict[str, Any], reason: str) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "device_id": self.device_id,
            "event_id": event.get("event_id"),
            "reason": reason,
        }
        self.rejected_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.rejected_log_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


_CONTROL_LOCK = threading.Lock()


class ControlStore:
    """File-based runtime control plane shared between simulator CLI and daemon.

    Structure of control.json:
      {
        "modes": { "<device_id>": "normal" | "offline" },
        "commands": [
          { "action": "spike" | "duplicate" | "burst" | "malformed",
            "device_id": "<device_id>" | null,
            "count": 15,
            "created_at": "..." }
        ]
      }
    """

    def __init__(self, buffer_dir: Path) -> None:
        self.path = Path(buffer_dir) / "control.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"modes": {}, "commands": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"modes": {}, "commands": []}
            data.setdefault("modes", {})
            data.setdefault("commands", [])
            return data
        except (OSError, json.JSONDecodeError):
            return {"modes": {}, "commands": []}

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        _atomic_write_text(self.path, json.dumps(data, indent=2) + "\n")

    def set_mode(self, device_ids: list[str], mode: str) -> None:
        with _CONTROL_LOCK:
            data = self._read_unlocked()
            for dev_id in device_ids:
                data["modes"][dev_id] = mode
            self._write_unlocked(data)

    def get_mode(self, device_id: str) -> str:
        with _CONTROL_LOCK:
            data = self._read_unlocked()
            return str(data["modes"].get(device_id, "normal"))

    def enqueue_command(
        self, action: str, device_ids: list[str], count: int = 1
    ) -> dict[str, Any]:
        with _CONTROL_LOCK:
            data = self._read_unlocked()
            cmd = {
                "action": action,
                "device_ids": device_ids,
                "count": count,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            data["commands"].append(cmd)
            self._write_unlocked(data)
            return cmd

    def pop_commands(self) -> list[dict[str, Any]]:
        with _CONTROL_LOCK:
            data = self._read_unlocked()
            cmds = list(data.get("commands", []))
            if cmds:
                data["commands"] = []
                self._write_unlocked(data)
            return cmds
