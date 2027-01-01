"""Cross-platform supervisor to start and cleanly stop all local backend services.

Usage:
  python scripts/start.py
  python scripts/start.py --no-simulator
  python scripts/start.py --only api,notifier,processor
  python scripts/start.py --duration 15
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"


def _python_exe() -> str:
    if os.name == "nt":
        candidate = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = PROJECT_ROOT / ".venv" / "bin" / "python"
    return str(candidate) if candidate.exists() else sys.executable


def _npm_exe() -> str:
    return "npm.cmd" if os.name == "nt" else "npm"


def _build_services() -> dict[str, tuple[list[str], Path]]:
    py = _python_exe()
    api_host = os.environ.get("API_HOST", "127.0.0.1")
    api_port = os.environ.get("API_PORT", "8000")
    return {
        "api": (
            [py, "-m", "uvicorn", "backend.app.main:app", "--host", api_host, "--port", api_port],
            PROJECT_ROOT,
        ),
        "notifier": ([py, "-m", "notifier.app"], PROJECT_ROOT),
        "processor": ([py, "-m", "backend.app.workers.processor"], PROJECT_ROOT),
        "offline_checker": ([py, "-m", "backend.app.workers.offline_checker"], PROJECT_ROOT),
        "dispatcher": ([py, "-m", "backend.app.workers.dispatcher"], PROJECT_ROOT),
        "simulator": ([py, "-m", "simulator.run"], PROJECT_ROOT),
        "frontend": ([_npm_exe(), "run", "dev"], PROJECT_ROOT / "frontend"),
    }


def _stop_processes(procs: list[tuple[str, subprocess.Popen, object, object]]) -> None:
    for name, proc, _out, _err in procs:
        if proc.poll() is None:
            print(f"Stopping {name} (PID {proc.pid})...")
            proc.terminate()

    deadline = time.monotonic() + 5.0
    for name, proc, out_f, err_f in procs:
        if proc.poll() is None:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                print(f"Force-killing {name} (PID {proc.pid})...")
                proc.kill()
                proc.wait(timeout=2.0)
        for fh in (out_f, err_f):
            try:
                fh.close()
            except OSError:
                pass


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")
    all_services = _build_services()

    parser = argparse.ArgumentParser(description="Start and cleanly stop local ops-platform processes.")
    parser.add_argument(
        "--only",
        help=f"Comma-separated subset of services ({','.join(all_services)}).",
    )
    parser.add_argument(
        "--no-simulator",
        action="store_true",
        help="Do not start the device simulator.",
    )
    parser.add_argument(
        "--no-frontend",
        action="store_true",
        help="Do not start the Vite React dashboard dev server.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=0.0,
        help="Optional runtime limit in seconds (0 = run until Ctrl+C).",
    )
    args = parser.parse_args()

    if args.only:
        selected = [s.strip() for s in args.only.split(",") if s.strip()]
        invalid = [s for s in selected if s not in all_services]
        if invalid:
            raise SystemExit(f"Unknown service(s): {', '.join(invalid)}")
    else:
        selected = list(all_services.keys())
        if args.no_simulator and "simulator" in selected:
            selected.remove("simulator")
        if args.no_frontend and "frontend" in selected:
            selected.remove("frontend")

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["PYTHONUNBUFFERED"] = "1"

    stopping = {"value": False}

    def _handle_stop(_signum, _frame) -> None:
        stopping["value"] = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _stop_signal := _handle_stop)

    procs: list[tuple[str, subprocess.Popen, object, object]] = []
    try:
        for name in selected:
            cmd, cwd = all_services[name]
            out_f = (LOG_DIR / f"{name}.log").open("a", encoding="utf-8")
            err_f = (LOG_DIR / f"{name}.err.log").open("a", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdout=out_f,
                stderr=err_f,
            )
            procs.append((name, proc, out_f, err_f))
            print(f"Started {name} (PID {proc.pid}) -> logs/{name}.log")

        end_time = time.monotonic() + args.duration if args.duration > 0 else None
        while not stopping["value"]:
            if end_time is not None and time.monotonic() >= end_time:
                print(f"Duration limit ({args.duration}s) reached; shutting down.")
                break
            for name, proc, _out, _err in procs:
                rc = proc.poll()
                if rc is not None:
                    print(f"Warning: {name} exited early with code {rc}. See logs/{name}.err.log")
                    stopping["value"] = True
                    break
            time.sleep(0.3)
    finally:
        _stop_processes(procs)
        print("All processes stopped.")


if __name__ == "__main__":
    main()
