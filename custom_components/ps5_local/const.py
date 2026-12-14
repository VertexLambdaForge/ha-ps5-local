"""Constants for the PlayStation 5 (local) integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DOMAIN = "ps5_local"

CONF_REGISTRATION = "registration"  # dict from ps5local.Registration.to_dict(); a secret
CONF_HOST_ID = "host_id"
CONF_MODE = "mode"  # entry.data: MODE_FULL (paired) or MODE_MONITOR (read-only, no pairing)

MODE_FULL = "full"
MODE_MONITOR = "monitor"

CONF_SCAN_INTERVAL = "scan_interval"  # seconds, in entry.options
DEFAULT_SCAN_INTERVAL = 5
MIN_SCAN_INTERVAL = 2
MAX_SCAN_INTERVAL = 60

# The console stops answering DDP while it changes power state (waking up, and for a good
# while after entering rest mode: measured 12-40 s of silence, with `standby` answers in
# between). Silence after a known state keeps that state for this many seconds before the
# console is reported as `off`. A console that answers something else is reported at once.
OFF_GRACE_SECONDS = 60

# Sony model used to make sure we are talking to a PS5 and not a PS4.
HOST_TYPE_PS5 = "PS5"


def entry_mode(data: Mapping[str, Any]) -> str:
    """Return the mode of a config entry's data; entries created before modes existed are full."""
    return MODE_MONITOR if data.get(CONF_MODE) == MODE_MONITOR else MODE_FULL
