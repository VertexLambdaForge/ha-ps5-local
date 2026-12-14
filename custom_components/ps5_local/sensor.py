"""Power-state sensor: ``on`` / ``standby`` / ``off``.

The media_player can only say on/off (``MediaPlayerState.STANDBY`` is deprecated in Home
Assistant), so this sensor keeps the distinction between rest mode and fully off.
"""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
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
    async_add_entities([Ps5PowerSensor(entry.runtime_data, entry)])


class Ps5PowerSensor(Ps5Entity, SensorEntity):
    _attr_translation_key = "power_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [state.value for state in HostState]

    def __init__(self, coordinator: Ps5Coordinator, entry: Ps5ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._console_id}_power_state"

    @property
    def native_value(self) -> str:
        return self.coordinator.data.state.value
