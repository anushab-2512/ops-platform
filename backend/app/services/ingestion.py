"""Business logic for device registration and batch event ingestion."""

from __future__ import annotations

import json
import logging
from datetime import timedelta, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.logging import device_id_var, event_id_var
from backend.app.core.security import generate_api_key, hash_api_key
from backend.app.db.models import (
    ActivityLog,
    ChangeFeed,
    Device,
    Event,
    Incident,
    RejectedEvent,
    Rule,
    utc_now,
)
from backend.app.db.repositories.devices import DeviceRepository
from backend.app.db.repositories.events import EventRepository
from backend.app.schemas.ingestion import (
    DeviceCreateRequest,
    DeviceCreateResponse,
    EventBatchResponse,
    EventResultItem,
    ValidatedEventInput,
)

logger = logging.getLogger(__name__)
_MYSQL_DUPLICATE_KEY_ERRNO = 1062


class IngestionError(Exception):
    """Base domain error for ingestion and device endpoints."""


class AuthenticationError(IngestionError):
    """Missing or invalid X-Device-Key header."""


class InvalidRequestError(IngestionError):
    """Malformed request body or invalid batch structure."""


class PayloadTooLargeError(IngestionError):
    """Request bytes or batch size exceeded configured limits."""


class BacklogLimitError(IngestionError):
    """Pending event backlog has reached the configured limit."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Pending event backlog limit reached")
        self.retry_after_seconds = retry_after_seconds


class LocationNotFoundError(IngestionError):
    """Referenced location code does not exist."""


class DeviceAlreadyExistsError(IngestionError):
    """Device ID is already registered."""


def _bound_json_payload(raw_item: Any, max_bytes: int) -> tuple[Any | None, str | None, bool]:
    """Serialize an item within max_bytes for storage in rejected_events."""
    try:
        serialized = json.dumps(raw_item, default=str, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        text = str(raw_item).encode("utf-8", errors="ignore")
        truncated = len(text) > max_bytes
        return None, text[:max_bytes].decode("utf-8", errors="ignore"), truncated

    if len(serialized) <= max_bytes:
        # Ensure pure JSON-serializable structure before storing in JSON column.
        try:
            normalized = json.loads(serialized.decode("utf-8"))
        except ValueError:
            return None, serialized.decode("utf-8", errors="ignore"), False
        return normalized, None, False

    return None, serialized[:max_bytes].decode("utf-8", errors="ignore"), True


def _bound_raw_bytes(raw_bytes: bytes, max_bytes: int) -> tuple[str, bool]:
    truncated = len(raw_bytes) > max_bytes
    snippet = raw_bytes[:max_bytes].decode("utf-8", errors="replace")
    return snippet, truncated


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors()[:3]:
        loc = ".".join(str(x) for x in err.get("loc", ()))
        msg = err.get("msg", "invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)[:500]


class IngestionService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.device_repo = DeviceRepository(session)
        self.event_repo = EventRepository(session)

    def authenticate_device(self, api_key: str | None) -> Device:
        if not api_key or not api_key.strip():
            raise AuthenticationError("Missing X-Device-Key header")

        key_hash = hash_api_key(api_key.strip())
        device = self.device_repo.get_device_by_api_key_hash(key_hash)
        if device is None:
            raise AuthenticationError("Invalid X-Device-Key header")
        return device

    def record_unauthenticated_rejection(self, reason: str, request_id: str) -> None:
        """Record metadata only (no raw payload/body) for unauthenticated requests."""
        self.event_repo.add_rejected_event(
            RejectedEvent(
                device_id=None,
                event_id=None,
                raw_payload=None,
                raw_body=None,
                is_truncated=False,
                reason=reason[:500],
                request_id=request_id,
                received_at=utc_now(),
            )
        )
        self.session.commit()

    def record_invalid_body_rejection(
        self,
        device: Device,
        raw_bytes: bytes,
        reason: str,
        request_id: str,
    ) -> None:
        """Record a bounded raw body snippet for an authenticated device."""
        raw_body, is_truncated = _bound_raw_bytes(
            raw_bytes, self.settings.max_rejected_payload_bytes
        )
        self.event_repo.add_rejected_event(
            RejectedEvent(
                device_id=device.id,
                event_id=None,
                raw_payload=None,
                raw_body=raw_body,
                is_truncated=is_truncated,
                reason=reason[:500],
                request_id=request_id,
                received_at=utc_now(),
            )
        )
        self.session.commit()

    def register_device(self, payload: DeviceCreateRequest, request_id: str) -> DeviceCreateResponse:
        location = self.device_repo.get_location_by_code(payload.location_code)
        if location is None:
            raise LocationNotFoundError(f"Location '{payload.location_code}' not found")

        if self.device_repo.get_device_by_id(payload.id) is not None:
            raise DeviceAlreadyExistsError(f"Device '{payload.id}' already exists")

        now = utc_now()
        raw_key = generate_api_key()
        device = Device(
            id=payload.id,
            name=payload.name,
            location_id=location.id,
            device_type=payload.device_type,
            api_key_hash=hash_api_key(raw_key),
            status="unknown",
            created_at=now,
            updated_at=now,
        )

        try:
            self.device_repo.add_device(device)
            self.event_repo.add_activity(
                ActivityLog(
                    category="device",
                    action="device.registered",
                    entity_type="device",
                    entity_id=device.id,
                    device_id=device.id,
                    actor_type="operator",
                    actor_id=None,
                    summary=f"Registered device '{device.id}' at location '{location.code}'.",
                    details={"device_type": device.device_type, "location_code": location.code},
                    created_at=now,
                )
            )
            self.event_repo.add_change(
                ChangeFeed(
                    entity_type="device",
                    entity_id=device.id,
                    action="created",
                    payload={
                        "id": device.id,
                        "name": device.name,
                        "location_code": location.code,
                        "device_type": device.device_type,
                        "status": device.status,
                    },
                    created_at=now,
                )
            )
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            orig_args = getattr(exc.orig, "args", ())
            if orig_args and orig_args[0] == _MYSQL_DUPLICATE_KEY_ERRNO:
                raise DeviceAlreadyExistsError(f"Device '{payload.id}' already exists") from exc
            raise

        logger.info(
            "Device registered",
            extra={"request_id": request_id, "device_id": device.id, "location_code": location.code},
        )
        return DeviceCreateResponse(
            id=device.id,
            name=device.name,
            location_id=location.id,
            location_code=location.code,
            device_type=device.device_type,
            status=device.status,
            api_key=raw_key,
            created_at=device.created_at,
        )

    def ingest_batch(
        self,
        authenticated_device: Device,
        raw_events: list[Any],
        request_id: str,
    ) -> EventBatchResponse:
        if len(raw_events) == 0:
            raise InvalidRequestError("'events' array must contain at least one event")

        if len(raw_events) > self.settings.max_batch_size:
            raise PayloadTooLargeError(
                f"Batch size {len(raw_events)} exceeds maximum {self.settings.max_batch_size}"
            )

        pending_count = self.event_repo.count_pending_events()
        if pending_count >= self.settings.max_pending_backlog:
            logger.warning(
                "Rejecting batch due to pending event backlog limit",
                extra={
                    "device_id": authenticated_device.id,
                    "pending_count": pending_count,
                    "limit": self.settings.max_pending_backlog,
                },
            )
            raise BacklogLimitError(self.settings.backlog_retry_after_seconds)

        received_at = utc_now()
        max_allowed_future = received_at + timedelta(seconds=self.settings.max_future_skew_seconds)

        # Lock the device row so concurrent batches serialize cleanly on device state
        # and duplicate event inserts avoid deadlocks.
        device = self.device_repo.get_device_by_id_for_update(authenticated_device.id)
        if device is None:
            raise AuthenticationError("Authenticated device no longer exists")

        dev_token = device_id_var.set(device.id)
        results: list[EventResultItem] = []
        seen_in_batch: set[str] = set()
        accepted_count = 0
        duplicate_count = 0
        rejected_count = 0
        latest_occurred_at = device.last_event_at
        latest_payload = device.last_payload

        try:
            for index, raw_item in enumerate(raw_events):
                raw_event_id = (
                    str(raw_item.get("event_id"))[:64]
                    if isinstance(raw_item, dict) and raw_item.get("event_id") is not None
                    else None
                )
                evt_token = event_id_var.set(raw_event_id)
                try:
                    if not isinstance(raw_item, dict):
                        self._reject_item(
                            device_id=device.id,
                            event_id=None,
                            raw_item=raw_item,
                            reason="Each event must be a JSON object",
                            request_id=request_id,
                            received_at=received_at,
                        )
                        results.append(
                            EventResultItem(
                                index=index,
                                event_id=None,
                                status="rejected",
                                reason="Each event must be a JSON object",
                            )
                        )
                        rejected_count += 1
                        continue

                    try:
                        parsed = ValidatedEventInput.model_validate(raw_item)
                    except ValidationError as exc:
                        reason = _format_validation_error(exc)
                        self._reject_item(
                            device_id=device.id,
                            event_id=raw_event_id,
                            raw_item=raw_item,
                            reason=reason,
                            request_id=request_id,
                            received_at=received_at,
                        )
                        results.append(
                            EventResultItem(
                                index=index,
                                event_id=raw_event_id,
                                status="rejected",
                                reason=reason,
                            )
                        )
                        rejected_count += 1
                        continue

                    if parsed.device_id != device.id:
                        reason = "device_id does not match authenticated device"
                        self._reject_item(
                            device_id=device.id,
                            event_id=parsed.event_id,
                            raw_item=raw_item,
                            reason=reason,
                            request_id=request_id,
                            received_at=received_at,
                        )
                        results.append(
                            EventResultItem(
                                index=index,
                                event_id=parsed.event_id,
                                status="rejected",
                                reason=reason,
                            )
                        )
                        rejected_count += 1
                        continue

                    occurred_at_utc = parsed.occurred_at.astimezone(timezone.utc)
                    if occurred_at_utc > max_allowed_future:
                        reason = (
                            f"occurred_at is more than {self.settings.max_future_skew_seconds} "
                            "seconds in the future"
                        )
                        self._reject_item(
                            device_id=device.id,
                            event_id=parsed.event_id,
                            raw_item=raw_item,
                            reason=reason,
                            request_id=request_id,
                            received_at=received_at,
                        )
                        results.append(
                            EventResultItem(
                                index=index,
                                event_id=parsed.event_id,
                                status="rejected",
                                reason=reason,
                            )
                        )
                        rejected_count += 1
                        continue

                    if parsed.event_id in seen_in_batch:
                        results.append(
                            EventResultItem(
                                index=index,
                                event_id=parsed.event_id,
                                status="duplicate",
                                reason="Duplicate event_id within batch",
                            )
                        )
                        duplicate_count += 1
                        continue
                    seen_in_batch.add(parsed.event_id)

                    event_row = Event(
                        event_id=parsed.event_id,
                        device_id=device.id,
                        type=parsed.type,
                        occurred_at=occurred_at_utc,
                        received_at=received_at,
                        payload=parsed.payload,
                        status="pending",
                        attempt_count=0,
                        request_id=request_id,
                    )
                    inserted = self.event_repo.insert_event_or_duplicate(event_row)
                    if not inserted:
                        results.append(
                            EventResultItem(
                                index=index,
                                event_id=parsed.event_id,
                                status="duplicate",
                                reason="Event already received",
                            )
                        )
                        duplicate_count += 1
                        continue

                    if latest_occurred_at is None or occurred_at_utc >= latest_occurred_at:
                        latest_occurred_at = occurred_at_utc
                        latest_payload = parsed.payload

                    self.event_repo.add_change(
                        ChangeFeed(
                            entity_type="event",
                            entity_id=parsed.event_id,
                            action="created",
                            payload={
                                "id": event_row.id,
                                "event_id": event_row.event_id,
                                "device_id": device.id,
                                "type": event_row.type,
                                "occurred_at": occurred_at_utc.isoformat(),
                                "received_at": received_at.isoformat(),
                                "payload": event_row.payload,
                                "status": event_row.status,
                            },
                            created_at=received_at,
                        )
                    )
                    results.append(
                        EventResultItem(
                            index=index,
                            event_id=parsed.event_id,
                            status="accepted",
                        )
                    )
                    accepted_count += 1
                finally:
                    event_id_var.reset(evt_token)

            # Update device reachability when at least one valid authenticated event arrived.
            if accepted_count > 0 or duplicate_count > 0:
                if device.last_seen_at is None or received_at > device.last_seen_at:
                    device.last_seen_at = received_at
                device.last_event_at = latest_occurred_at
                device.last_payload = latest_payload
                device.updated_at = received_at

                if device.status != "online":
                    old_status = device.status
                    device.status = "online"
                    self.event_repo.add_activity(
                        ActivityLog(
                            category="device",
                            action="device.online",
                            entity_type="device",
                            entity_id=device.id,
                            device_id=device.id,
                            actor_type="device",
                            actor_id=device.id,
                            summary=f"Device '{device.id}' changed status from {old_status} to online.",
                            details={"previous_status": old_status, "new_status": "online"},
                            created_at=received_at,
                        )
                    )
                    self.event_repo.add_change(
                        ChangeFeed(
                            entity_type="device",
                            entity_id=device.id,
                            action="status_changed",
                            payload={
                                "id": device.id,
                                "previous_status": old_status,
                                "status": "online",
                                "last_seen_at": device.last_seen_at.isoformat(),
                                "last_event_at": (
                                    device.last_event_at.isoformat()
                                    if device.last_event_at
                                    else None
                                ),
                            },
                            created_at=received_at,
                        )
                    )

                # Mark any active offline incidents as recovered (keep open for operator resolve).
                # Do a non-locking snapshot lookup of candidate IDs first so we never lock
                # unrelated threshold/event_type incidents held by the worker (avoiding AB-BA deadlocks).
                offline_rule_ids = select(Rule.id).where(Rule.rule_type == "offline")
                candidate_ids = list(
                    self.session.scalars(
                        select(Incident.id).where(
                            Incident.device_id == device.id,
                            Incident.status.in_(("open", "acknowledged")),
                            Incident.recovered_at.is_(None),
                            Incident.rule_id.in_(offline_rule_ids),
                        )
                    ).all()
                )
                offline_incidents = (
                    list(
                        self.session.scalars(
                            select(Incident)
                            .where(
                                Incident.id.in_(candidate_ids),
                                Incident.status.in_(("open", "acknowledged")),
                                Incident.recovered_at.is_(None),
                            )
                            .with_for_update()
                        ).all()
                    )
                    if candidate_ids
                    else []
                )
                for off_inc in offline_incidents:
                    off_inc.recovered_at = received_at
                    off_inc.updated_at = received_at
                    self.event_repo.add_activity(
                        ActivityLog(
                            category="incident",
                            action="incident.recovered",
                            entity_type="incident",
                            entity_id=str(off_inc.id),
                            device_id=device.id,
                            actor_type="device",
                            actor_id=device.id,
                            summary=(
                                f"Device '{device.id}' reported again; offline incident "
                                f"#{off_inc.id} marked recovered."
                            ),
                            details={"recovered_at": received_at.isoformat()},
                            created_at=received_at,
                        )
                    )
                    self.event_repo.add_change(
                        ChangeFeed(
                            entity_type="incident",
                            entity_id=str(off_inc.id),
                            action="recovered",
                            payload={
                                "id": off_inc.id,
                                "device_id": device.id,
                                "status": off_inc.status,
                                "recovered_at": received_at.isoformat(),
                            },
                            created_at=received_at,
                        )
                    )

            self.session.commit()
        finally:
            device_id_var.reset(dev_token)

        logger.info(
            "Batch processed",
            extra={
                "device_id": device.id,
                "accepted": accepted_count,
                "duplicate": duplicate_count,
                "rejected": rejected_count,
            },
        )
        return EventBatchResponse(
            request_id=request_id,
            received_at=received_at,
            accepted=accepted_count,
            duplicate=duplicate_count,
            rejected=rejected_count,
            results=results,
        )

    def _reject_item(
        self,
        device_id: str,
        event_id: str | None,
        raw_item: Any,
        reason: str,
        request_id: str,
        received_at,
    ) -> None:
        raw_payload, raw_body, is_truncated = _bound_json_payload(
            raw_item, self.settings.max_rejected_payload_bytes
        )
        self.event_repo.add_rejected_event(
            RejectedEvent(
                device_id=device_id,
                event_id=event_id,
                raw_payload=raw_payload,
                raw_body=raw_body,
                is_truncated=is_truncated,
                reason=reason[:500],
                request_id=request_id,
                received_at=received_at,
            )
        )
        logger.warning(
            "Event rejected",
            extra={
                "device_id": device_id,
                "event_id": event_id,
                "reason": reason,
                "is_truncated": is_truncated,
            },
        )
