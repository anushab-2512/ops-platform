"""Unit tests for API key security, config defaults, and structured JSON logging."""

from __future__ import annotations

import json
import logging

from backend.app.core.config import Settings
from backend.app.core.logging import (
    JsonFormatter,
    device_id_var,
    event_id_var,
    request_id_var,
)
from backend.app.core.security import KEY_PREFIX, generate_api_key, hash_api_key, verify_api_key


def test_api_key_generation_and_verification() -> None:
    key = generate_api_key()
    assert key.startswith(KEY_PREFIX)
    assert len(key) > 30

    digest = hash_api_key(key)
    assert len(digest) == 64
    assert digest != key
    assert verify_api_key(key, digest) is True
    assert verify_api_key(key + "x", digest) is False
    assert verify_api_key("", digest) is False
    assert verify_api_key(key, "") is False


def test_settings_parse_cors_origins() -> None:
    cfg = Settings(cors_origins="http://127.0.0.1:5173, http://localhost:5173 ,")
    assert cfg.cors_origin_list == ["http://127.0.0.1:5173", "http://localhost:5173"]


def test_json_formatter_includes_context_vars() -> None:
    formatter = JsonFormatter()
    req_tok = request_id_var.set("req-123")
    dev_tok = device_id_var.set("sensor-north-01")
    evt_tok = event_id_var.set("evt-456")
    try:
        record = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Event ingested",
            args=(),
            exc_info=None,
        )
        data = json.loads(formatter.format(record))
        assert data["message"] == "Event ingested"
        assert data["request_id"] == "req-123"
        assert data["device_id"] == "sensor-north-01"
        assert data["event_id"] == "evt-456"
        assert data["level"] == "INFO"
    finally:
        request_id_var.reset(req_tok)
        device_id_var.reset(dev_tok)
        event_id_var.reset(evt_tok)
