"""Repository helpers for devices and locations."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Device, Location


class DeviceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_location_by_code(self, code: str) -> Location | None:
        return self.session.scalar(select(Location).where(Location.code == code))

    def get_device_by_id(self, device_id: str) -> Device | None:
        return self.session.get(Device, device_id)

    def get_device_by_id_for_update(self, device_id: str) -> Device | None:
        stmt = select(Device).where(Device.id == device_id).with_for_update()
        return self.session.scalar(stmt)

    def get_device_by_api_key_hash(self, key_hash: str) -> Device | None:
        return self.session.scalar(select(Device).where(Device.api_key_hash == key_hash))

    def add_device(self, device: Device) -> Device:
        self.session.add(device)
        self.session.flush()
        return device

    def list_devices_with_locations(self) -> list[tuple[Device, Location]]:
        stmt = (
            select(Device, Location)
            .join(Location, Location.id == Device.location_id)
            .order_by(Device.id.asc())
        )
        return list(self.session.execute(stmt).all())
