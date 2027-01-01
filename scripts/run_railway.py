"""Single-service Railway entrypoint: migrate, seed idempotently, and supervise all processes.

Runs:
  - api (FastAPI serving dashboard + API on 0.0.0.0:$PORT)
  - notifier (mock notifier bound strictly to 127.0.0.1:$NOTIFIER_PORT)
  - processor (event worker)
  - offline_checker (offline detection worker)
  - dispatcher (notification outbox worker)
  - simulator (optional, enabled by default; controlled via SIMULATOR_ENABLED)

Unlike scripts/start.py (used locally on Windows), if any child crashes here,
the supervisor logs an ERROR with exit code and restart count, and restarts
only the crashed child with exponential backoff.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.config import Settings, get_settings
from backend.app.core.logging import configure_logging
from backend.app.db.session import build_engine, reset_engine
from scripts.seed import seed

logger = logging.getLogger("railway.supervisor")


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    cmd: list[str]
    cwd: Path = PROJECT_ROOT
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class ManagedProcess:
    spec: ServiceSpec
    proc: subprocess.Popen | None = None
    started_at: float = 0.0
    restart_count: int = 0
    backoff_attempts: int = 0
    next_restart_at: float = 0.0


def _is_truthy(value: str | None, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() not in ("0", "false", "no", "off")


def _compute_backoff(attempts: int, base_seconds: float, max_seconds: float) -> float:
    return min(base_seconds * (2 ** max(attempts - 1, 0)), max_seconds)


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "backend" / "migrations"))
    # Avoid configparser % interpolation on URL-encoded passwords.
    cfg.attributes["sqlalchemy_url"] = database_url
    return cfg


def wait_for_database(settings: Settings, timeout_seconds: float = 90.0) -> None:
    """Block until MySQL responds to SELECT 1, retrying with short backoff."""
    deadline = time.monotonic() + timeout_seconds
    attempt = 0
    while True:
        attempt += 1
        engine = build_engine(settings.database_url, settings)
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            logger.info("Database connection ready", extra={"attempt": attempt})
            return
        except SQLAlchemyError as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.error(
                    "Database did not become ready before timeout",
                    extra={"timeout_seconds": timeout_seconds, "error": str(exc)},
                )
                raise
            delay = min(1.0 * attempt, 5.0, remaining)
            logger.warning(
                "Waiting for database to become ready",
                extra={"attempt": attempt, "retry_in_seconds": round(delay, 1)},
            )
            time.sleep(delay)
        finally:
            engine.dispose()


def run_migrations_and_seed(settings: Settings) -> None:
    """Run Alembic migrations and idempotent seeding without deleting data."""
    logger.info("Running database migrations (alembic upgrade head)")
    command.upgrade(_alembic_config(settings.database_url), "head")

    reset_engine()
    created_keys = seed()
    logger.info(
        "Idempotent seed finished",
        extra={"newly_created_devices": len(created_keys)},
    )
    if created_keys and not (settings.device_keys_json or settings.device_key_seed):
        logger.warning(
            "Seed created devices with random keys because neither DEVICE_KEY_SEED "
            "nor DEVICE_KEYS_JSON is set. Restarts may break simulator authentication."
        )


def build_railway_services(env: dict[str, str] | None = None) -> list[ServiceSpec]:
    source = os.environ if env is None else env
    py = sys.executable
    port = str(source.get("PORT") or source.get("API_PORT") or "8000")
    notifier_port = str(source.get("NOTIFIER_PORT") or "8001")
    internal_api_url = f"http://127.0.0.1:{port}"
    internal_notifier_url = f"http://127.0.0.1:{notifier_port}"

    common_env = {
        "PYTHONPATH": str(PROJECT_ROOT),
        "PYTHONUNBUFFERED": "1",
        "NOTIFIER_HOST": "127.0.0.1",
        "NOTIFIER_PORT": notifier_port,
        "NOTIFIER_URL": f"{internal_notifier_url}/notify",
        "NOTIFIER_ADMIN_BASE_URL": internal_notifier_url,
    }

    services = [
        ServiceSpec(
            name="notifier",
            cmd=[py, "-m", "notifier.app"],
            env={**common_env},
        ),
        ServiceSpec(
            name="api",
            cmd=[
                py,
                "-m",
                "uvicorn",
                "backend.app.main:app",
                "--host",
                "0.0.0.0",
                "--port",
                port,
                "--workers",
                "1",
            ],
            env={**common_env},
        ),
        ServiceSpec(
            name="processor",
            cmd=[py, "-m", "backend.app.workers.processor"],
            env={**common_env},
        ),
        ServiceSpec(
            name="offline_checker",
            cmd=[py, "-m", "backend.app.workers.offline_checker"],
            env={**common_env},
        ),
        ServiceSpec(
            name="dispatcher",
            cmd=[py, "-m", "backend.app.workers.dispatcher"],
            env={**common_env},
        ),
    ]

    if _is_truthy(source.get("SIMULATOR_ENABLED"), default=True):
        services.append(
            ServiceSpec(
                name="simulator",
                cmd=[py, "-m", "simulator.run"],
                env={
                    **common_env,
                    "SIMULATOR_API_URL": internal_api_url,
                },
            )
        )

    return services


class Supervisor:
    """Supervises child processes, logs crashes loudly, and restarts failed children."""

    def __init__(
        self,
        specs: list[ServiceSpec],
        *,
        base_env: dict[str, str] | None = None,
        retry_base_seconds: float = 1.0,
        retry_max_seconds: float = 30.0,
        healthy_reset_seconds: float = 60.0,
        poll_interval_seconds: float = 0.5,
        shutdown_timeout_seconds: float = 10.0,
        on_event: Callable[[str, ManagedProcess, int | None], None] | None = None,
    ) -> None:
        self.base_env = dict(os.environ if base_env is None else base_env)
        self.retry_base_seconds = retry_base_seconds
        self.retry_max_seconds = retry_max_seconds
        self.healthy_reset_seconds = healthy_reset_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.shutdown_timeout_seconds = shutdown_timeout_seconds
        self.on_event = on_event
        self.managed = [ManagedProcess(spec=spec) for spec in specs]
        self._stopping = False

    def request_stop(self) -> None:
        self._stopping = True

    def _start_child(self, item: ManagedProcess, now: float) -> None:
        env = self.base_env.copy()
        env.update(item.spec.env)
        proc = subprocess.Popen(item.spec.cmd, cwd=item.spec.cwd, env=env)
        item.proc = proc
        item.started_at = now
        item.next_restart_at = 0.0
        logger.info(
            "Started child service",
            extra={
                "component": item.spec.name,
                "pid": proc.pid,
                "restart_count": item.restart_count,
            },
        )
        if self.on_event:
            self.on_event("started", item, None)

    def start_all(self) -> None:
        now = time.monotonic()
        for item in self.managed:
            self._start_child(item, now)

    def step(self, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        for item in self.managed:
            if self._stopping:
                return
            if item.proc is None:
                if current >= item.next_restart_at:
                    self._start_child(item, current)
                continue

            rc = item.proc.poll()
            if rc is None:
                continue

            uptime = max(0.0, current - item.started_at)
            if uptime >= self.healthy_reset_seconds:
                item.backoff_attempts = 0
            item.backoff_attempts += 1
            item.restart_count += 1
            delay = _compute_backoff(
                item.backoff_attempts,
                self.retry_base_seconds,
                self.retry_max_seconds,
            )
            item.proc = None
            item.next_restart_at = current + delay
            logger.error(
                "Child service crashed; scheduling restart",
                extra={
                    "component": item.spec.name,
                    "exit_code": rc,
                    "uptime_seconds": round(uptime, 2),
                    "restart_count": item.restart_count,
                    "retry_in_seconds": round(delay, 2),
                },
            )
            if self.on_event:
                self.on_event("crashed", item, rc)

    def stop_all(self) -> None:
        self._stopping = True
        for item in self.managed:
            if item.proc is not None and item.proc.poll() is None:
                logger.info(
                    "Stopping child service",
                    extra={"component": item.spec.name, "pid": item.proc.pid},
                )
                item.proc.terminate()

        deadline = time.monotonic() + self.shutdown_timeout_seconds
        for item in self.managed:
            if item.proc is None or item.proc.poll() is not None:
                continue
            remaining = max(0.1, deadline - time.monotonic())
            try:
                item.proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                logger.warning(
                    "Force-killing child service",
                    extra={"component": item.spec.name, "pid": item.proc.pid},
                )
                item.proc.kill()
                item.proc.wait(timeout=2.0)

    def run(self, max_duration_seconds: float = 0.0) -> None:
        self.start_all()
        end_at = time.monotonic() + max_duration_seconds if max_duration_seconds > 0 else None
        try:
            while not self._stopping:
                if end_at is not None and time.monotonic() >= end_at:
                    break
                self.step()
                time.sleep(self.poll_interval_seconds)
        finally:
            self.stop_all()


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    if not settings.basic_auth_enabled:
        logger.warning(
            "BASIC_AUTH_USERNAME/BASIC_AUTH_PASSWORD are not set; public site protection is disabled."
        )

    db_wait_s = float(os.environ.get("STARTUP_DB_WAIT_SECONDS", "90"))
    wait_for_database(settings, timeout_seconds=db_wait_s)
    run_migrations_and_seed(settings)

    specs = build_railway_services()
    supervisor = Supervisor(specs)

    def _handle_signal(signum, _frame) -> None:
        logger.info("Received shutdown signal", extra={"signal": signum})
        supervisor.request_stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    logger.info(
        "Starting Railway supervisor",
        extra={"services": [s.name for s in specs]},
    )
    supervisor.run()
    logger.info("All child services stopped cleanly")


if __name__ == "__main__":
    main()
