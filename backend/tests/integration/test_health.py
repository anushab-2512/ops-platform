"""Integration tests for /health/live and /health/ready endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.api import health as health_module
from backend.app.main import app


def test_health_live_returns_ok_and_request_id() -> None:
    client = TestClient(app)
    resp = client.get("/health/live")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("X-Request-ID")


def test_health_ready_returns_ok_when_db_reachable(migrated_test_engine, monkeypatch) -> None:
    monkeypatch.setattr(health_module, "check_db_ready", lambda: True)
    client = TestClient(app)
    resp = client.get("/health/ready")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "up"}


def test_health_ready_returns_503_when_db_unavailable(monkeypatch) -> None:
    def _fail():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(health_module, "check_db_ready", _fail)
    client = TestClient(app)
    resp = client.get("/health/ready")
    assert resp.status_code == 503
    assert resp.json() == {"status": "unavailable", "database": "down"}
