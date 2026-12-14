"""DataUpdateCoordinator: polls the console state over DDP."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_HOST_ID, DOMAIN, OFF_GRACE_SECONDS
from .ps5local import HostState, HostStatus, Ps5Client, Ps5Error

_LOGGER = logging.getLogger(__name__)

type Ps5ConfigEntry = ConfigEntry[Ps5Coordinator]


class Ps5Coordinator(DataUpdateCoordinator[HostStatus]):
    """Polls DDP. A console that does not answer is ``off``, not an error.

    The console is also silent while it changes power state, so silence right after a known
    state (``on`` or ``standby``) is not reported as ``off`` until ``off_grace`` seconds passed.
    """

    config_entry: Ps5ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: Ps5ConfigEntry,
        client: Ps5Client,
        interval: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
            always_update=False,  # HostStatus is comparable: no state writes while nothing changes
        )
        self.client = client
        # Last status in which the console answered: keeps name/firmware available while it is off.
        self.last_known: HostStatus | None = None
        # Platforms forwarded for this entry (depends on its mode); set by async_setup_entry.
        self.platforms: list[Platform] = []
        self.off_grace: float = OFF_GRACE_SECONDS
        self._now: Callable[[], float] = time.monotonic  # replaced by tests
        self._silent_since: float | None = None  # first poll without an answer, or None

    async def _async_update_data(self) -> HostStatus:
        try:
            status = await self.client.async_status()
        except Ps5Error as err:
            # Only real local failures land here (cannot open a socket, malformed reply).
            raise UpdateFailed(f"cannot query the console: {err}") from err
        if status.state is not HostState.OFF:
            self._silent_since = None
            self.last_known = status
            self._sync_device_version(status)
            return status
        # No answer. If the console was on or in rest mode a moment ago this is most likely a
        # power-state transition: keep reporting that state for a while.
        previous = self.data
        if previous is not None and previous.state is not HostState.OFF:
            now = self._now()
            if self._silent_since is None:
                self._silent_since = now
            if now - self._silent_since < self.off_grace:
                return previous
        return status

    @callback
    def async_set_updated_data(self, data: HostStatus) -> None:
        """Data set by a command: a fresh answer, so the silence timer starts over."""
        self._silent_since = None
        super().async_set_updated_data(data)

    def _sync_device_version(self, status: HostStatus) -> None:
        """``device_info`` is only read when an entity is added: push firmware changes ourselves."""
        if not status.system_version:
            return
        console_id = self.config_entry.data.get(CONF_HOST_ID) or self.config_entry.unique_id
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, str(console_id)), self.config_entry.entry_id
        )
        if device is not None and device.sw_version != status.system_version:
            registry.async_update_device(device.id, sw_version=status.system_version)
