"""``binary_sensor``: the console is on (rest mode and off both read as not on).

It works without pairing, so it is created in both the read-only and the full-control mode.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import Ps5ConfigEntry, Ps5Coordinator
from .entity import Ps5Entity
from .ps5local import HostState

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Ps5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([Ps5PowerBinarySensor(entry.runtime_data, entry)])


class Ps5PowerBinarySensor(Ps5Entity, BinarySensorEntity):
    _attr_translation_key = "power"
    _attr_device_class = BinarySensorDeviceClass.POWER

    def __init__(self, coordinator: Ps5Coordinator, entry: Ps5ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._console_id}_power"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.state is HostState.ON
