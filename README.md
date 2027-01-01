# Real-Time Operations Platform

A local-first real-time fleet monitoring and alerting platform built with FastAPI, SQLAlchemy 2, MySQL 8 (InnoDB, `READ COMMITTED`, UTC), React + Vite (JavaScript with `// @ts-check`, JSDoc, and ESLint), Server-Sent Events (SSE), and a lightweight Python device simulator.

**No Docker, Redis, or Kafka required.**

## Prerequisites

- Python 3.11+ (tested on Python 3.13.2)
- Node.js 18+ and npm (tested on Node 24.18.0)
- MySQL Server 8.0 running locally (tested on 8.0.43)
- Git

## Setup

1. Run the cross-platform Python setup script (creates `.env`, `.venv`, installs dependencies, creates databases, runs Alembic migrations, and seeds initial data):
   ```powershell
   python scripts/setup.py
   ```
   If your MySQL credentials differ from `.env.example`, edit `.env` (`DATABASE_URL` and `TEST_DATABASE_URL`) and rerun:
   ```powershell
   .venv\Scripts\python.exe scripts/setup.py --skip-install
   ```
   *(If your password has special characters such as `@`, `#`, or `%`, URL-encode them in `.env`. Both Alembic and `setup.py` handle `%`-encoded passwords.)*

2. Install frontend packages:
   ```powershell
   npm --prefix frontend install
   ```

3. Generate and save local device API keys for the simulator (gitignored at `simulator/device_keys.local.json`):
   ```powershell
   .venv\Scripts\python.exe scripts/rotate_device_keys.py --seed-devices
   ```

## Start everything

```powershell
.venv\Scripts\python.exe scripts/start.py
```

Open the dashboard at `http://127.0.0.1:5173`. API runs at `http://127.0.0.1:8000`; mock notifier runs at `http://127.0.0.1:8001`.

Press `Ctrl+C` to stop all child processes cleanly. Flags:
- `--no-simulator`: skip starting the simulator daemon
- `--no-frontend`: skip starting Vite
- `--only api,notifier,processor`: run a subset of services
- `--duration 30`: stop automatically after 30 seconds

Logs are written to `logs/<service>.log` and `logs/<service>.err.log` (gitignored).

## Run tests, lint, and build

Tests run against `TEST_DATABASE_URL` (separate real MySQL database) and **refuse to run** if `TEST_DATABASE_URL` points to `DATABASE_URL`:

```powershell
.venv\Scripts\python.exe -m pytest
npm --prefix frontend run lint
npm --prefix frontend run build
```

## Simulator commands

While `simulator/run.py` is running (started by `scripts/start.py`), control it via `simulator/cli.py`:

```powershell
.venv\Scripts\python.exe -m simulator.cli normal --device sensor-north-01
.venv\Scripts\python.exe -m simulator.cli spike --device sensor-north-01 --count 1
.venv\Scripts\python.exe -m simulator.cli offline --device sensor-north-01
.venv\Scripts\python.exe -m simulator.cli reconnect --device sensor-north-01
.venv\Scripts\python.exe -m simulator.cli duplicate --device sensor-north-01
.venv\Scripts\python.exe -m simulator.cli burst --device sensor-north-01 --count 15
.venv\Scripts\python.exe -m simulator.cli malformed --device sensor-north-01
```

Add `--send-now` to send immediately from the CLI instead of queuing for the daemon.

## Stop or restart a single service

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Select-Object ProcessId, CommandLine | Format-Table -Wrap
Stop-Process -Id <PID> -Force

# Restart only one service
.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
.venv\Scripts\python.exe -m backend.app.workers.processor
.venv\Scripts\python.exe -m backend.app.workers.offline_checker
.venv\Scripts\python.exe -m backend.app.workers.dispatcher
.venv\Scripts\python.exe -m notifier.app
```

## 5-minute demo

1. Start all services:
   ```powershell
   .venv\Scripts\python.exe scripts/start.py
   ```
2. Open `http://127.0.0.1:5173` and keep **Overview** or **Live Events** open.
3. In a second terminal, run the scripted demo walkthrough:
   ```powershell
   .venv\Scripts\python.exe scripts/demo.py
   ```
   This sends `normal`, `spike`, `duplicate`, `malformed`, and out-of-order `burst` events, inspects `/api/v1/incidents`, `/api/v1/rules/evaluations`, `/api/v1/notifications`, notifier `/admin/deliveries`, and `/metrics`.
4. **Simulate offline & replay:**
   ```powershell
   .venv\Scripts\python.exe -m simulator.cli offline --device sensor-north-01
   # Wait ~2+ minutes or inspect simulator/buffer/sensor-north-01.jsonl growing
   .venv\Scripts\python.exe -m simulator.cli reconnect --device sensor-north-01
   ```
5. **Simulate notifier outage & recovery:**
   ```powershell
   Invoke-RestMethod -Uri "http://127.0.0.1:8001/admin/fail" -Method POST -ContentType "application/json" -Body '{"enabled":true}'
   .venv\Scripts\python.exe -m simulator.cli spike --device pump-west-01
   # Open Failures -> Failed Notifications in dashboard
   Invoke-RestMethod -Uri "http://127.0.0.1:8001/admin/fail" -Method POST -ContentType "application/json" -Body '{"enabled":false}'
   ```
6. **Acknowledge & resolve** incidents in the **Incidents** tab (switch Operator at the bottom of the left sidebar; two browser tabs clicking simultaneously show the `409 Conflict` guard).

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — diagram, data flow, guarantees, trade-offs, limitations
- [docs/PROTOCOL.md](docs/PROTOCOL.md) — ingestion protocol, event schema, duplicates, out-of-order, reconnection, SSE
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — live deployment, monitoring, security, and scaling notes
- [docs/TRACEABILITY.md](docs/TRACEABILITY.md) — requirement-to-code-and-test matrix

## Local limitations (summary)

- No operator login is enforced in local mode (`POST /api/v1/devices`, rules, incidents, and notifications are open on localhost).
- Tables `change_feed`, `rule_evaluations`, `activity_log`, and `rejected_events` grow without automatic retention/cleanup.
- See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#limitations) for the full list.
