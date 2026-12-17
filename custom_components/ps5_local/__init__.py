"""PlayStation 5 (local) integration: state, turn on and standby over the LAN."""

from __future__ import annotations

import logging

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from .const import (
    CONF_HOST_ID,
    CONF_REGISTRATION,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    MODE_MONITOR,
    entry_mode,
)
from .coordinator import Ps5ConfigEntry, Ps5Coordinator
from .ps5local import Ps5Client, Registration

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.MEDIA_PLAYER, Platform.SENSOR, Platform.BINARY_SENSOR]
# Without a pairing there is no way to wake or put the console to rest: state only.
MONITOR_PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: Ps5ConfigEntry) -> bool:
    """Set up a console from a config entry (no new pairing needed after a restart)."""
    monitor = entry_mode(entry.data) == MODE_MONITOR
    registration: Registration | None = None
    if not monitor:  # a read-only entry has no registration; DDP needs none
        try:
            registration = Registration.from_dict(entry.data[CONF_REGISTRATION])
        except (KeyError, TypeError) as err:
            raise ConfigEntryAuthFailed("the stored registration is missing or invalid") from err

    # DDP reports host IDs in upper case and lookups use that spelling: align older entries.
    if entry.unique_id and entry.unique_id != entry.unique_id.upper():
        hass.config_entries.async_update_entry(entry, unique_id=entry.unique_id.upper())

    client = Ps5Client(
        entry.data[CONF_HOST],
        registration,
        expected_host_id=entry.data.get(CONF_HOST_ID) or entry.unique_id,
    )
    interval = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    coordinator = Ps5Coordinator(hass, entry, client, interval)
    await coordinator.async_config_entry_first_refresh()
    coordinator.platforms = MONITOR_PLATFORMS if monitor else PLATFORMS
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, coordinator.platforms)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: Ps5ConfigEntry) -> bool:
    """Unload a config entry."""
    # The mode may have changed since setup (upgrade to full control): unload what was loaded.
    return await hass.config_entries.async_unload_platforms(entry, entry.runtime_data.platforms)
