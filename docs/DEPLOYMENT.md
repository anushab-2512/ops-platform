# Deployment, Monitoring, Security, and Scaling Notes

*(Reference guide only — the current build is strictly local with no Docker and no live deployment.)*

## 1. Process topology (no Docker required)

Run each component as a supervised always-on OS service (e.g., `systemd`, Supervisor, or Windows services) with restart-on-failure:

- `api`: `uvicorn backend.app.main:app --host 0.0.0.0 --port 8000` (2+ workers behind a reverse proxy)
- `processor`: `python -m backend.app.workers.processor` (horizontally scalable — `FOR UPDATE SKIP LOCKED` prevents double-claiming)
- `offline_checker`: `python -m backend.app.workers.offline_checker` (1–2 instances; `open_key` keeps incidents unique)
- `dispatcher`: `python -m backend.app.workers.dispatcher` (horizontally scalable — `SKIP LOCKED` + `locked_at` reclaim)
- `notifier`: replace `notifier/app.py` with the client's real webhook/email/Slack/SMS gateway honoring `Idempotency-Key`
- `frontend`: build static bundle (`npm --prefix frontend run build`) and serve `frontend/dist/` from Nginx, Caddy, or a CDN with `VITE_API_URL` set at build time

## 2. Environment variables

Configure all URLs, ports, secrets, and limits via environment variables (never commit `.env`):
- `DATABASE_URL` (use a dedicated least-privilege MySQL user, never `root`)
- `API_HOST`, `API_PORT`, `CORS_ORIGINS`, `VITE_API_URL`
- `NOTIFIER_URL`, `NOTIFICATION_HTTP_TIMEOUT_SECONDS`, `NOTIFICATION_MAX_ATTEMPTS`
- `MAX_REQUEST_BYTES`, `MAX_BATCH_SIZE`, `MAX_PENDING_BACKLOG`, `BACKLOG_RETRY_AFTER_SECONDS`
- `HEARTBEAT_INTERVAL_SECONDS`, `HEARTBEAT_STALE_SECONDS`, `DEFAULT_OFFLINE_AFTER_SECONDS`
- `LATE_EVENT_WINDOW_SECONDS`, `SSE_POLL_INTERVAL_SECONDS`, `SSE_OVERLAP_ID_WINDOW`

## 3. Reverse proxy & SSE

Serve behind Nginx or Caddy terminating TLS (HTTPS):
- Disable response buffering for `/api/v1/stream` (`proxy_buffering off;`, `X-Accel-Buffering: no;`, long `proxy_read_timeout`, HTTP/1.1 keep-alive).
- Verify live SSE delivery through the actual host proxy (many CDNs buffer small responses unless explicitly disabled).

## 4. Security checklist for production

- Require **operator authentication** (e.g., JWT/OIDC session + RBAC) on every non-device endpoint: `POST /api/v1/devices`, rules CRUD, incidents, notifications, overview, activity, failures, `/metrics`, and `/api/v1/stream`.
- Store operator passwords with Argon2id or bcrypt in `operators.password_hash`.
- Rotate device API keys periodically; keep per-device TLS-only transmission (`X-Device-Key`).
- Restrict `/metrics` and `/health/ready` to internal networks or authenticated scrapers.
- Never log `X-Device-Key`, `DATABASE_URL`, or raw unauthenticated payloads.
- Enforce NTP clock sync on API, workers, and MySQL servers.

## 5. Monitoring & alerting

- **Probes:** `/health/live` (process up) and `/health/ready` (MySQL reachable, returns `503` when down).
- **Metrics (`GET /metrics`):** alert on:
  - `backlog.oldest_pending_age_seconds` rising above SLA (e.g., > 60s)
  - `backlog.pending_events` approaching `max_pending_backlog` (`429` risk)
  - `failures.dead_events > 0` or sudden jump in `failures.rejected_events`
  - `notifications.dead > 0` or `notifications.failed` growing
  - Any `heartbeats[].status` equal to `stale` or `down`
- **Structured JSON logs:** ship stdout JSON logs (with `request_id`, `device_id`, `event_id`) to Loki/ELK/CloudWatch.

## 6. Scaling & retention

- **Database:** enable automated daily backups + binlog point-in-time recovery, monitor InnoDB buffer pool hit rate, and add retention/archival jobs for `events`, `change_feed`, `rule_evaluations`, `activity_log`, and `rejected_events`.
- **High-throughput ingestion path:** when MySQL write throughput saturates (e.g., > 5k–10k events/s sustained), add Redis/Kafka in front of ingestion and partition/shard `events` by time or tenant.
- **SSE fan-out:** when hundreds of operators watch live dashboards simultaneously, replace per-connection MySQL polling with a single DB tailer broadcasting via in-memory pub/sub (or Redis pub/sub across API replicas).
- **Clock skew / multi-instance heartbeats:** use MySQL `UTC_TIMESTAMP(6)` for heartbeat timestamps across hosts and configure `heartbeat_stale_seconds` carefully for rolling deploys.

## 7. Railway trial deployment (two services)

This repository includes Railway-only deployment files (`Dockerfile`, `.dockerignore`, `railway.toml`, `scripts/run_railway.py`). Local Windows development remains completely Docker-free and unchanged.

**Architecture:**
1. **MySQL** service (Railway managed MySQL 8 with persistent volume).
2. **App** service (one container built from `Dockerfile`): serves the built React dashboard (`VITE_API_URL="/"`, producing relative same-origin URLs) and FastAPI API on the single public `$PORT`, runs `alembic upgrade head` and idempotent `scripts/seed.py` on startup, and supervises `api`, `notifier` (bound to `127.0.0.1:8001` only), `processor`, `offline_checker`, `dispatcher`, and optional `simulator`.

**Protection:**
- When `BASIC_AUTH_USERNAME` and `BASIC_AUTH_PASSWORD` are set, HTTP Basic Auth protects the dashboard, assets, all operator APIs, `/metrics`, `/health/ready`, `/api/v1/stream` (SSE works automatically on the same origin), and `/api/v1/notifier/admin/*`.
- Only `GET /health/live` stays unauthenticated (for Railway's healthcheck), and `POST /api/v1/events` continues authenticating devices via `X-Device-Key`.
- Raw notifier `/admin/*` endpoints are bound to loopback only inside the container and are not directly reachable from the public internet.

**Recommended low-credit Railway variables for the app service:**
- `DATABASE_URL` = `${{MySQL.MYSQL_URL}}` (or leave unset and let `MYSQL_URL` auto-normalize to `mysql+pymysql://...?charset=utf8mb4`)
- `BASIC_AUTH_USERNAME` = chosen username
- `BASIC_AUTH_PASSWORD` = strong random password
- `DEVICE_KEY_SEED` = strong random secret (set before first deploy so container restarts never break seeded device keys; never commit it)
- `SIMULATOR_ENABLED` = `true` (set `false` to pause simulator traffic and save credit)
- `SIMULATOR_INTERVAL_SECONDS` = `30`
- `WORKER_POLL_INTERVAL_SECONDS` = `2`
- `OFFLINE_CHECK_INTERVAL_SECONDS` = `15`
- `HEARTBEAT_INTERVAL_SECONDS` = `15`
- `HEARTBEAT_STALE_SECONDS` = `60`
- `DEFAULT_OFFLINE_AFTER_SECONDS` = `180`
- `SSE_POLL_INTERVAL_SECONDS` = `2`
- `DB_POOL_SIZE` = `2`, `DB_MAX_OVERFLOW` = `2`, `DB_POOL_RECYCLE_SECONDS` = `300`
