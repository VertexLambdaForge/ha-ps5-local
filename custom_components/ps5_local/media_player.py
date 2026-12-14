"""``media_player`` entity: on / standby / off, with turn_on and turn_off."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import Ps5ConfigEntry, Ps5Coordinator
from .entity import Ps5Entity
from .ps5local import (
    HostState,
    HostStatus,
    Ps5AuthError,
    Ps5BusyError,
    Ps5ConnectionError,
    Ps5Error,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1  # never run two power commands at once (the console allows one session)

# MediaPlayerState.STANDBY is deprecated in Home Assistant: rest mode is reported as "off" here
# and as "standby" by the power-state sensor.
_STATE_MAP = {
    HostState.ON: MediaPlayerState.ON,
    HostState.STANDBY: MediaPlayerState.OFF,
    HostState.OFF: MediaPlayerState.OFF,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Ps5ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the console entity."""
    async_add_entities([Ps5MediaPlayer(entry.runtime_data, entry)])


class Ps5MediaPlayer(Ps5Entity, MediaPlayerEntity):
    """A PS5. Game and cover art are not available locally (the PS5 does not report them)."""

    _attr_name = None  # the entity takes the device name
    _attr_supported_features = MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF

    def __init__(self, coordinator: Ps5Coordinator, entry: Ps5ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = self._console_id

    @property
    def state(self) -> MediaPlayerState:
        return _STATE_MAP[self.coordinator.data.state]

    # --- commands --------------------------------------------------------------------------

    async def async_turn_on(self) -> None:
        """Wake the console from standby."""
        await self._run("wake", self.coordinator.client.async_wake, HostState.ON)

    async def async_turn_off(self) -> None:
        """Put the console in standby."""
        await self._run("standby", self.coordinator.client.async_standby, HostState.STANDBY)

    async def _run(
        self, action: str, call: Callable[[], Awaitable[HostStatus]], wanted: HostState
    ) -> None:
        try:
            status = await call()
        except Ps5BusyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="console_busy"
            ) from err
        except Ps5AuthError as err:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="registration_revoked"
            ) from err
        except Ps5ConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_reach",
                translation_placeholders={"detail": str(err)},
            ) from err
        except Ps5Error as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"detail": str(err)},
            ) from err

        self.coordinator.async_set_updated_data(status)
        # "wake" on a console already on, or "standby" on one already resting, is a no-op: fine.
        if status.state is not wanted and not (
            action == "standby" and status.state is HostState.OFF
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"{action}_timeout",
            )
