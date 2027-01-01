"""Mock notification service with failure injection and idempotency support.

Run standalone:
  python -m notifier.app
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logger = logging.getLogger("notifier")


class FailModeRequest(BaseModel):
    enabled: bool
    status_code: int = 503


class NotifierState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.fail_mode = False
        self.fail_status_code = 503
        self.deliveries: dict[str, dict[str, Any]] = {}
        self.total_requests = 0
        self.duplicate_requests = 0
        self.failed_requests = 0


def create_notifier_app() -> FastAPI:
    app = FastAPI(title="Mock Notifier", version="0.1.0")
    state = NotifierState()
    app.state.notifier_state = state

    @app.get("/health")
    def health() -> dict[str, Any]:
        with state._lock:
            return {
                "status": "degraded" if state.fail_mode else "ok",
                "fail_mode": state.fail_mode,
                "received_count": len(state.deliveries),
                "duplicate_requests": state.duplicate_requests,
                "failed_requests": state.failed_requests,
            }

    @app.post("/notify")
    async def notify(
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        payload = await request.json()
        key = idempotency_key or (
            payload.get("idempotency_key") if isinstance(payload, dict) else None
        )
        if not key:
            raise HTTPException(status_code=400, detail="Missing Idempotency-Key header")

        with state._lock:
            state.total_requests += 1
            if state.fail_mode:
                state.failed_requests += 1
                return JSONResponse(
                    status_code=state.fail_status_code,
                    content={"status": "failed", "detail": "Mock notifier failure mode enabled"},
                )

            if key in state.deliveries:
                state.duplicate_requests += 1
                return JSONResponse(
                    status_code=200,
                    content={"status": "duplicate", "idempotency_key": key},
                )

            record = {
                "idempotency_key": key,
                "received_at": datetime.now(timezone.utc).isoformat(),
                "payload": payload,
            }
            state.deliveries[key] = record
            return JSONResponse(
                status_code=200,
                content={"status": "delivered", "idempotency_key": key},
            )

    @app.post("/admin/fail")
    def set_fail_mode(req: FailModeRequest) -> dict[str, Any]:
        with state._lock:
            state.fail_mode = req.enabled
            state.fail_status_code = req.status_code
            return {"fail_mode": state.fail_mode, "status_code": state.fail_status_code}

    @app.get("/admin/deliveries")
    def list_deliveries() -> dict[str, Any]:
        with state._lock:
            return {
                "count": len(state.deliveries),
                "duplicate_requests": state.duplicate_requests,
                "failed_requests": state.failed_requests,
                "deliveries": list(state.deliveries.values()),
            }

    @app.post("/admin/reset")
    def reset() -> dict[str, str]:
        with state._lock:
            state.fail_mode = False
            state.fail_status_code = 503
            state.deliveries.clear()
            state.total_requests = 0
            state.duplicate_requests = 0
            state.failed_requests = 0
        return {"status": "reset"}

    return app


app = create_notifier_app()


def main() -> None:
    host = os.environ.get("NOTIFIER_HOST", "127.0.0.1")
    port = int(os.environ.get("NOTIFIER_PORT", "8001"))
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
