"""Base entity shared by the media_player and the power-state sensor."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_HOST_ID, CONF_REGISTRATION, DOMAIN
from .coordinator import Ps5ConfigEntry, Ps5Coordinator

_MANUFACTURER = "Sony Interactive Entertainment"
_MODEL = "PlayStation 5"


class Ps5Entity(CoordinatorEntity[Ps5Coordinator]):
    """Entities of one console share a device and the coordinator.

    "off" is a normal state, so availability is just the coordinator's: only a failed local
    query (not an unanswered console) makes the entities unavailable.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: Ps5Coordinator, entry: Ps5ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._console_id: str = entry.data.get(CONF_HOST_ID) or entry.unique_id or entry.entry_id

    @property
    def device_info(self) -> DeviceInfo:
        info = self.coordinator.last_known
        registration = self._entry.data.get(CONF_REGISTRATION) or {}
        connections = set()
        if mac := registration.get("mac"):
            connections.add((CONNECTION_NETWORK_MAC, format_mac(mac)))
        identifiers = {(DOMAIN, self._console_id)}
        name = info.host_name if info and info.host_name else self._entry.title
        if info and info.system_version:
            return DeviceInfo(
                identifiers=identifiers,
                connections=connections,
                manufacturer=_MANUFACTURER,
                model=_MODEL,
                name=name,
                sw_version=info.system_version,
            )
        # Firmware unknown (HA started while the console is off): leave it out, because an
        # explicit None would wipe the version stored on the device.
        return DeviceInfo(
            identifiers=identifiers,
            connections=connections,
            manufacturer=_MANUFACTURER,
            model=_MODEL,
            name=name,
        )
