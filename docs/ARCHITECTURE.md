# Architecture

This document matches the implemented code directly. Every component, arrow, table, and folder below exists in the repository.

## Component diagram

```mermaid
flowchart LR
  S["Device simulator (simulator/run.py, cli.py)"] -->|"POST /api/v1/events (X-Device-Key)"| A["FastAPI API (backend/app/main.py)"]
  A -->|"events, rejected_events, devices, activity_log, change_feed, heartbeats"| DB[("MySQL 8 (InnoDB, READ COMMITTED, UTC)")]
  DB -->|"SELECT ... FOR UPDATE SKIP LOCKED"| P["Processor worker (workers/processor.py)"]
  P -->|"rule_evaluations, incidents, incident_events, notifications, activity_log, change_feed, done"| DB
  DB -->|"heartbeats, devices, offline rules"| O["Offline checker (workers/offline_checker.py)"]
  O -->|"offline status, incidents, notifications, rule_evaluations, activity_log, change_feed"| DB
  DB -->|"claim pending/failed outbox"| D["Dispatcher worker (workers/dispatcher.py)"]
  D -->|"POST /notify (Idempotency-Key) outside DB tx"| N["Mock notifier (notifier/app.py)"]
  D -->|"sent / failed / dead, activity_log, change_feed"| DB
  DB -->|"change_feed (overlap window)"| A
  A -->|"REST + SSE (/api/v1/stream)"| UI["React dashboard (frontend/src)"]
```

*Note: `BUILD_PROMPT.md` grouped processing, offline checks, and notification dispatch into one logical `worker` box. The implementation runs them as three focused processes (`processor`, `offline_checker`, `dispatcher`) so a slow HTTP notification or timer sweep never blocks event processing.*

## Folder structure

```text
ops-platform/
  README.md
  .env.example
  requirements.txt
  alembic.ini
  pytest.ini
  backend/
    app/
      api/          # devices.py, health.py, incidents.py, ingest.py, notifications.py, rules.py, stream.py
      schemas/      # incidents.py, ingestion.py, notifications.py, rules.py
      services/     # heartbeats.py, incidents.py, ingestion.py, notifications.py, rules.py
      db/           # models.py, session.py, repositories/ (devices, events, incidents, notifications, rules)
      workers/      # processor.py, offline_checker.py, dispatcher.py
      core/         # config.py, logging.py, security.py
      main.py
    migrations/     # env.py, script.py.mako, versions/0001_initial_schema.py
    tests/          # conftest.py, unit/, integration/, failure/
  notifier/         # app.py
  simulator/        # __init__.py, buffer.py, client.py, run.py, cli.py
  frontend/
    src/            # api/, components/, hooks/, pages/, utils/, App.jsx, main.jsx, styles.css
  scripts/          # setup.py, seed.py, rotate_device_keys.py, start.py, demo.py
  docs/             # ARCHITECTURE.md, DEPLOYMENT.md, PROTOCOL.md, TRACEABILITY.md
```

Layering rule: routes call services (or simple read repositories), services call repositories, and React components call `frontend/src/api/client.js`.

## MySQL 8 schema (14 tables)

All tables use InnoDB, `utf8mb4` (`utf8mb4_0900_ai_ci`), `READ COMMITTED`, and UTC `DATETIME(6)`.

| Table | Purpose | Key constraints / indexes |
|---|---|---|
| `locations` | Site/branch grouping for operator routing | `UNIQUE (code)` |
| `operators` | On-call operators (`password_hash` nullable locally) | `UNIQUE (email)` |
| `operator_locations` | Assigns operators to locations | `PK (operator_id, location_id)`, `IDX (location_id)` |
| `devices` | Device identity, hashed API key, `status` (`unknown`/`online`/`offline`), `last_seen_at`, `last_event_at`, `last_payload` | `UNIQUE (api_key_hash)`, `IDX (status, last_seen_at)` |
| `events` | Durable ingestion queue & history (`pending`/`done`/`dead`) | `UNIQUE (device_id, event_id)`, `IDX (status, next_retry_at, id)` |
| `rejected_events` | Audit log of invalid/unauthorized submissions (payload stored only when authenticated and bounded) | `IDX (received_at)`, `IDX (device_id, received_at)` |
| `rules` | `threshold`, `event_type`, and `offline` rules with optional location/type/device filters | `IDX (enabled, rule_type)`, `IDX (location_id, device_type, device_id)` |
| `incidents` | Alert lifecycle (`open`/`acknowledged`/`resolved`), `open_key`, `silence_started_at`, `recovered_at` | `UNIQUE (open_key)`, `IDX (rule_id, device_id, resolved_at)` |
| `incident_events` | Links `opened`, `repeat`, and `late_event` events to incidents | `PK (incident_id, event_id)`, `IDX (event_id)` |
| `rule_evaluations` | Every rule evaluation (`matched`, `not_matched`, `suppressed`) with plain reason | `UNIQUE (event_id, rule_id)`, `IDX (rule_id, device_id, evaluated_at)` |
| `notifications` | Transactional outbox (`pending`/`sending`/`sent`/`failed`/`dead`) | `UNIQUE (incident_id, operator_id)`, `UNIQUE (idempotency_key)` |
| `change_feed` | Append-only compact event stream for SSE | `IDX (created_at)` |
| `activity_log` | Human-readable timeline of device, incident, rule, and notification changes | `IDX (created_at)`, `IDX (category, created_at)` |
| `heartbeats` | Liveness and continuous `uptime_since` per `(component, instance_id)` | `PK (component, instance_id)`, `IDX (component, last_heartbeat_at)` |

## Data flow

1. **Ingestion (`POST /api/v1/events`):**
   - Reads body bounded by `MAX_REQUEST_BYTES` (`413`).
   - Authenticates `X-Device-Key` via SHA-256 hash lookup (`401`; no raw payload stored).
   - Validates JSON and `events` array (`400`; bounded snippet saved for authenticated devices) and batch length (`413`).
   - Checks pending event backlog against `MAX_PENDING_BACKLOG` (`429` + `Retry-After`).
   - Locks `devices(id)` (`FOR UPDATE`), validates each event independently, rejects future timestamps > `MAX_FUTURE_SKEW_SECONDS` (300s) and mismatched `device_id`s per event, deduplicates via savepoint + `UNIQUE (device_id, event_id)`.
   - Updates `last_seen_at` (server time), sets device `online`, updates `last_event_at`/`last_payload` only when `occurred_at` is newer or equal, marks active unrecovered offline incidents `recovered_at` (using a non-locking snapshot lookup first so unrelated threshold incidents are never locked), writes `activity_log` and `change_feed`, commits, and only then returns `202`.
2. **Event processing (`backend/app/workers/processor.py`):**
   - Claims one pending event per transaction via `SELECT ... FOR UPDATE SKIP LOCKED`.
   - Evaluates matching `threshold` and `event_type` rules.
   - Applies late-event checks before active-incident deduplication:
     - Within `LATE_EVENT_WINDOW_SECONDS` before the earliest non-historical resolved incident's `first_event_at`: attaches as `late_event` without reopening.
     - Earlier than that window: attaches to one shared `[Historical]` resolved incident per `(rule_id, device_id)` (no notifications queued).
   - Enforces at most one active incident per `(rule_id, device_id)` via nullable `UNIQUE (open_key)`.
   - Enqueues `notifications` rows in the same transaction when opening a new non-historical incident.
   - Writes `rule_evaluations`, `activity_log`, `change_feed`, sets `events.status = 'done'`, and commits together.
   - On processing error: rolls back, increments `attempt_count` in a separate transaction with exponential backoff, marks `dead` after `EVENT_MAX_ATTEMPTS` (5).
   - On MySQL unavailability: rolls back and backs off **without** consuming `attempt_count`.
3. **Offline detection (`backend/app/workers/offline_checker.py`):**
   - Skips completely when the latest `api` heartbeat is missing, marked `down`, or older than `HEARTBEAT_STALE_SECONDS`.
   - Measures silence from `max(device.last_seen_at or device.created_at, max(api_uptime_since, checker_uptime_since))` so outages and restarts cause no false alarms.
   - Marks devices `offline` after `DEFAULT_OFFLINE_AFTER_SECONDS` even if no offline rule exists.
   - Opens at most one offline incident per silence period (`silence_started_at`), does not bump `occurrence_count` on repeated checks, and writes `rule_evaluations` only when outcome changes.
   - Cleans up old heartbeat rows (`max(300, stale_seconds * 15)` seconds).
4. **Notification dispatch (`backend/app/workers/dispatcher.py`):**
   - Reclaims stuck `sending` rows older than `NOTIFICATION_LOCK_TIMEOUT_SECONDS`.
   - Claims one due notification, marks `sending` with `locked_at`, **commits**.
   - Calls `POST /notify` with `Idempotency-Key` **outside** any DB transaction.
   - Records `sent`, `failed` (with exponential backoff), or `dead` (after `NOTIFICATION_MAX_ATTEMPTS`), emitting `activity_log` and `change_feed`.
5. **Live updates (`GET /api/v1/stream`):**
   - Polls `change_feed` with an overlap window (`id > cursor - SSE_OVERLAP_ID_WINDOW`) and bounded `seen_ids` set so out-of-order commits arrive once without duplicates.
   - Frontend (`useChangeStream.js`) displays `connected` / `reconnecting` / `stale`, deduplicates by `change.id`, reloads fresh REST snapshots on reconnect, and resumes from the last seen cursor.

## Guarantees

- **Processing guarantee: at-least-once with idempotent effects.**
  - Duplicate event ingestion is prevented by `UNIQUE (device_id, event_id)`.
  - Duplicate active incidents are prevented by nullable `UNIQUE (open_key)`.
  - Duplicate outbox entries are prevented by `UNIQUE (incident_id, operator_id)` and `UNIQUE (idempotency_key)`.
  - Duplicate webhook deliveries are ignored by the mock notifier's idempotency-key store.
- **Atomicity per event:** Rule evaluations, incident updates, outbox rows, activity log, change feed, and marking the event `done` commit or roll back as one transaction.
- **Safe concurrent incident actions:** `acknowledge` and `resolve` use conditional atomic `UPDATE ... WHERE id=:id AND status IN (...)`; simultaneous requests yield one `200` and one `409 Conflict`.
- **Lock ordering & deadlock handling:**
  - Ingestion locks `devices(id)` (`FOR UPDATE`) and inserts `events`; for offline recovery it does a non-locking snapshot lookup first and only locks specific unrecovered offline incident IDs.
  - The processor locks an existing `events` row (`SKIP LOCKED`), reads `devices` via snapshot read, and writes `incidents`/`rule_evaluations`. InnoDB still takes an implicit shared (`S`) lock on `devices(id)` for FK checks on those inserts.
  - Both ingestion and processor retry MySQL deadlock (`1213`) and lock-wait timeout (`1205`) up to 6 times without failing ingestion or burning event `attempt_count`.

## Alternatives considered & trade-offs

- **MySQL queue (`SKIP LOCKED`) vs. Redis/Kafka:** Avoids running extra infrastructure for a small/medium fleet and gives transactional coupling between events, incidents, outbox, and `change_feed`. Trade-off: lower ceiling at very high write rates (tens of thousands/sec).
- **SSE + `change_feed` vs. WebSockets:** One-way server→browser updates match dashboard needs, reconnect natively with `EventSource`, and work over standard HTTP. Trade-off: polling MySQL every 0.5s adds light steady read load per connected dashboard client.
- **Per-file simulator control plane vs. HTTP/socket IPC:** Atomic per-device mode files and per-command drop files eliminate cross-process overwrites with zero extra ports or brokers. Trade-off: local filesystem only.
- **SHA-256 API keys vs. bcrypt:** Device API keys are 256-bit CSPRNG tokens (not human passwords), so SHA-256 allows fast O(1) indexed lookup during bursts while remaining resistant to brute force.

## Limitations

1. **At-least-once notifications:** If the dispatcher crashes after the HTTP POST reaches the notifier and before committing `status = 'sent'`, the row will be reclaimed and re-sent. Duplicate delivery is mitigated by `Idempotency-Key`, which downstream providers must honor.
2. **No local operator login:** Operator endpoints (`POST /api/v1/devices`, rules, incidents, notifications, metrics, overview) have no authentication in local mode. Public deployments must add auth and HTTPS (see `docs/DEPLOYMENT.md`).
3. **Unbounded table growth:** `change_feed`, `rule_evaluations`, `activity_log`, and `rejected_events` have no automatic retention/pruning job yet (only old `heartbeats` rows are cleaned up).
4. **Database outage test scope:** Automated outage tests point a separate engine at an unreachable localhost port (`127.0.0.1:33999`) rather than killing the host MySQL server mid-transaction.
5. **Single-node simulator buffer:** `simulator/buffer/` lives on the local filesystem without encryption or disk-quota eviction.
6. **Wall-clock UTC assumptions:** Future-skew checks and heartbeats rely on host UTC clocks being reasonably synchronized (NTP in production).
7. **No automated browser E2E suite:** Frontend checks cover ESLint (`// @ts-check` + JSDoc) and Vite production builds; browser rendering and live SSE reconnection in Chrome were verified manually.
