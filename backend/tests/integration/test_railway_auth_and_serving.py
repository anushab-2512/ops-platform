"""Tests for single-port serving, Basic Auth, Railway config, stable keys, and supervision."""

from __future__ import annotations

import base64
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.core.config import Settings, get_settings, normalize_mysql_url
from backend.app.core.security import (
    derive_device_api_key,
    hash_api_key,
    resolve_seed_device_keys,
    verify_api_key,
)
from backend.app.db.models import Device, Location, utc_now
from backend.app.db.session import get_db
from backend.app.main import create_app
from scripts.run_railway import ServiceSpec, Supervisor, build_railway_services
from scripts.seed import DEVICES as SEED_DEVICES, seed


def _basic_header(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _make_fake_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>ops-spa-index</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ops-asset');", encoding="utf-8")
    return dist


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    dist = _make_fake_dist(tmp_path)
    base = {
        "app_env": "railway-test",
        "serve_frontend": True,
        "frontend_dist_dir": str(dist),
        "basic_auth_username": "admin",
        "basic_auth_password": "secret-pass-value",
        "notifier_admin_proxy_enabled": True,
        "heartbeat_interval_seconds": 60,
        "heartbeat_stale_seconds": 120,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_normalize_mysql_url_handles_railway_and_percent_encoded_passwords():
    raw = "mysql://user:p%40ss%25word@mysql.railway.internal:3306/railway"
    assert (
        normalize_mysql_url(raw)
        == "mysql+pymysql://user:p%40ss%25word@mysql.railway.internal:3306/railway?charset=utf8mb4"
    )
    already = "mysql+pymysql://u:p%25@host:3306/db?charset=utf8mb4&ssl=true"
    assert normalize_mysql_url(already) == already


def test_settings_reads_mysql_url_fallback_and_rejects_partial_basic_auth(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("MYSQL_URL", "mysql://railway:pw%251@db.internal:3306/railway")
    cfg = Settings(_env_file=None)
    assert (
        cfg.database_url
        == "mysql+pymysql://railway:pw%251@db.internal:3306/railway?charset=utf8mb4"
    )
    assert cfg.basic_auth_enabled is False

    with pytest.raises(ValueError, match="BASIC_AUTH_USERNAME"):
        Settings(_env_file=None, basic_auth_username="only-user", basic_auth_password="")


def test_basic_auth_protects_ui_apis_metrics_sse_and_keeps_health_live_open(
    tmp_path: Path, db_session
):
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    app.dependency_overrides[get_db] = lambda: (yield db_session)

    with TestClient(app) as client:
        # Only /health/live stays open without Basic Auth.
        r_live = client.get("/health/live")
        assert r_live.status_code == 200
        assert r_live.json() == {"status": "ok"}

        # Everything else rejects unauthenticated requests with 401 + WWW-Authenticate.
        for path in (
            "/",
            "/incidents",
            "/assets/app.js",
            "/health/ready",
            "/metrics",
            "/api/v1/overview",
            "/api/v1/devices",
            "/api/v1/incidents",
            "/api/v1/events/recent",
            "/api/v1/stream",
            "/api/v1/notifier/admin/health",
            "/api/v1/notifier/admin/deliveries",
            "/admin/deliveries",
        ):
            r = client.get(path)
            assert r.status_code == 401, f"Expected 401 for {path}, got {r.status_code}"
            assert "Basic" in r.headers.get("WWW-Authenticate", "")

        assert client.post("/api/v1/notifier/admin/fail", json={"enabled": True}).status_code == 401
        assert client.post("/api/v1/notifier/admin/reset").status_code == 401

        # Wrong password fails.
        assert client.get("/", headers=_basic_header("admin", "wrong")).status_code == 401

        # Authenticated requests serve SPA HTML, assets, APIs, and 404 for unknown API paths.
        auth = _basic_header("admin", "secret-pass-value")
        r_root = client.get("/", headers=auth)
        assert r_root.status_code == 200
        assert "ops-spa-index" in r_root.text

        r_route = client.get("/incidents/42", headers=auth)
        assert r_route.status_code == 200
        assert "ops-spa-index" in r_route.text

        r_asset = client.get("/assets/app.js", headers=auth)
        assert r_asset.status_code == 200
        assert "ops-asset" in r_asset.text

        r_missing_api = client.get("/api/v1/does-not-exist", headers=auth)
        assert r_missing_api.status_code == 404
        assert r_missing_api.json() == {"detail": "Not found"}

        r_overview = client.get("/api/v1/overview", headers=auth)
        assert r_overview.status_code == 200

        # Path traversal attempt must not escape dist root.
        r_trav = client.get("/../secret.txt", headers=auth)
        assert r_trav.status_code == 200
        assert "ops-spa-index" in r_trav.text


def test_device_ingest_still_uses_device_key_when_basic_auth_enabled(
    tmp_path: Path, db_session
):
    loc = Location(code="loc-a", name="Loc A", timezone="UTC", created_at=utc_now())
    db_session.add(loc)
    db_session.flush()
    api_key = "ops_test_device_key_for_railway"
    dev = Device(
        id="dev-railway-1",
        name="Railway Dev 1",
        location_id=loc.id,
        device_type="sensor",
        api_key_hash=hash_api_key(api_key),
        status="unknown",
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db_session.add(dev)
    db_session.commit()

    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    app.dependency_overrides[get_db] = lambda: (yield db_session)

    with TestClient(app) as client:
        # Missing device key still returns 401 (device auth, not Basic Auth challenge).
        r_no_key = client.post("/api/v1/events", json={"events": []})
        assert r_no_key.status_code == 401
        assert "WWW-Authenticate" not in r_no_key.headers

        # Valid X-Device-Key succeeds without Basic Auth.
        payload = {
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "device_id": "dev-railway-1",
                    "type": "reading",
                    "occurred_at": utc_now().isoformat(),
                    "payload": {"temperature": 22.5},
                }
            ]
        }
        r_ok = client.post("/api/v1/events", headers={"X-Device-Key": api_key}, json=payload)
        assert r_ok.status_code == 202
        assert r_ok.json()["accepted"] == 1


def test_sse_stream_works_with_basic_auth(tmp_path: Path, migrated_test_engine, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", str(migrated_test_engine.url.render_as_string(hide_password=False)))
    get_settings.cache_clear()
    try:
        from backend.app.db.session import reset_engine

        reset_engine()
        cfg = _make_settings(tmp_path)
        app = create_app(cfg)
        auth = _basic_header("admin", "secret-pass-value")

        with TestClient(app) as client:
            with client.stream("GET", "/api/v1/stream", headers=auth) as resp:
                assert resp.status_code == 200
                assert "text/event-stream" in resp.headers.get("content-type", "")
                first_lines = []
                for line in resp.iter_lines():
                    first_lines.append(line)
                    if line.startswith("data:"):
                        break
                assert any("event: ready" in ln for ln in first_lines)
    finally:
        get_settings.cache_clear()
        from backend.app.db.session import reset_engine

        reset_engine()


def test_notifier_admin_proxy_requires_basic_auth_and_forwards(tmp_path: Path, monkeypatch):
    received: dict[str, object] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_GET(self):
            if self.path == "/admin/deliveries":
                self._send_json(200, {"count": 1, "deliveries": [{"id": "k1"}]})
            elif self.path == "/health":
                self._send_json(200, {"status": "ok", "fail_mode": False})
            else:
                self._send_json(404, {"detail": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            received["path"] = self.path
            received["body"] = json.loads(raw.decode("utf-8"))
            self._send_json(200, {"ok": True, "path": self.path})

        def _send_json(self, code: int, obj: dict):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("NOTIFIER_ADMIN_BASE_URL", f"http://127.0.0.1:{port}")
        get_settings.cache_clear()
        cfg = _make_settings(tmp_path, notifier_admin_base_url=f"http://127.0.0.1:{port}")
        app = create_app(cfg)
        auth = _basic_header("admin", "secret-pass-value")

        with TestClient(app) as client:
            assert client.get("/api/v1/notifier/admin/deliveries").status_code == 401
            r_del = client.get("/api/v1/notifier/admin/deliveries", headers=auth)
            assert r_del.status_code == 200
            assert r_del.json()["count"] == 1

            r_fail = client.post(
                "/api/v1/notifier/admin/fail",
                headers=auth,
                json={"enabled": True, "status_code": 503},
            )
            assert r_fail.status_code == 200
            assert received == {
                "path": "/admin/fail",
                "body": {"enabled": True, "status_code": 503},
            }
    finally:
        server.shutdown()
        server.server_close()
        get_settings.cache_clear()


def test_deterministic_seed_device_keys_survive_reseed(migrated_test_engine, db_session, monkeypatch):
    db_url = migrated_test_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("DEVICE_KEY_SEED", "unit-test-master-seed")
    monkeypatch.delenv("DEVICE_KEYS_JSON", raising=False)
    get_settings.cache_clear()

    from backend.app.db.session import reset_engine

    reset_engine()
    try:
        created_first = seed()
        assert len(created_first) == len(SEED_DEVICES)
        expected_key = derive_device_api_key("unit-test-master-seed", "sensor-north-01")
        assert created_first["sensor-north-01"] == expected_key

        # Second seed (simulating container restart) must not create or overwrite keys/rows.
        created_second = seed()
        assert created_second == {}

        dev = db_session.scalar(select(Device).where(Device.id == "sensor-north-01"))
        assert dev is not None
        assert verify_api_key(expected_key, dev.api_key_hash)

        # Even if DEVICE_KEY_SEED is unset locally, resolve_seed_device_keys returns None.
        assert resolve_seed_device_keys(["sensor-north-01"], env={}) is None
    finally:
        get_settings.cache_clear()
        reset_engine()


def test_local_default_leaves_auth_disabled_and_frontend_unmounted(tmp_path: Path, db_session):
    cfg = _make_settings(
        tmp_path,
        basic_auth_username="",
        basic_auth_password="",
        serve_frontend=False,
        notifier_admin_proxy_enabled=False,
    )
    app = create_app(cfg)
    app.dependency_overrides[get_db] = lambda: (yield db_session)
    with TestClient(app) as client:
        assert client.get("/api/v1/overview").status_code == 200
        assert client.get("/").status_code == 404
        assert client.get("/api/v1/notifier/admin/health").status_code == 404


def test_build_railway_services_and_supervisor_restarts_crashed_child():
    services = build_railway_services({"PORT": "9090", "NOTIFIER_PORT": "8011", "SIMULATOR_ENABLED": "true"})
    names = [s.name for s in services]
    assert names == ["notifier", "api", "processor", "offline_checker", "dispatcher", "simulator"]
    api_spec = next(s for s in services if s.name == "api")
    assert "0.0.0.0" in api_spec.cmd and "9090" in api_spec.cmd
    sim_spec = next(s for s in services if s.name == "simulator")
    assert sim_spec.env["SIMULATOR_API_URL"] == "http://127.0.0.1:9090"
    assert api_spec.env["NOTIFIER_HOST"] == "127.0.0.1"

    services_no_sim = build_railway_services({"SIMULATOR_ENABLED": "false"})
    assert "simulator" not in [s.name for s in services_no_sim]

    events: list[tuple[str, str, int | None]] = []

    def _record(kind: str, item, rc: int | None):
        events.append((kind, item.spec.name, rc))

    crash_spec = ServiceSpec(
        name="flaky",
        cmd=[sys.executable, "-c", "import sys; sys.exit(7)"],
    )
    sup = Supervisor(
        [crash_spec],
        retry_base_seconds=0.2,
        retry_max_seconds=1.0,
        poll_interval_seconds=0.05,
        on_event=_record,
    )
    try:
        sup.start_all()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and sup.managed[0].restart_count < 2:
            sup.step()
            time.sleep(0.05)
    finally:
        sup.stop_all()

    assert sup.managed[0].restart_count >= 2
    assert any(kind == "crashed" and name == "flaky" and rc == 7 for kind, name, rc in events)
    assert sum(1 for kind, name, _ in events if kind == "started" and name == "flaky") >= 2
