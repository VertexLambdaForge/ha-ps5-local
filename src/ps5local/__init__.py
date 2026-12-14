"""Minimal async local-network client for PlayStation 5."""

from .client import Ps5Client
from .ddp import DDP_PORT, async_search, async_wait_for_state, async_wake, async_wake_and_wait
from .errors import (
    Ps5AuthError,
    Ps5BusyError,
    Ps5ConnectionError,
    Ps5Error,
    Ps5ProtocolError,
    Ps5RegistrationError,
)
from .models import DiscoveredConsole, HostState, HostStatus, Registration
from .register import account_id_to_base64, async_register
from .scan import (
    MAX_BROADCAST_ADDRESSES,
    MAX_SCAN_ADDRESSES,
    Ps5BroadcastAddressError,
    Ps5ScanRangeError,
    async_discover_broadcast,
    async_scan_subnet,
    parse_broadcast_addresses,
    parse_scan_network,
)
from .session import async_standby

__all__ = [
    "DDP_PORT",
    "MAX_BROADCAST_ADDRESSES",
    "MAX_SCAN_ADDRESSES",
    "DiscoveredConsole",
    "HostState",
    "HostStatus",
    "Ps5AuthError",
    "Ps5BroadcastAddressError",
    "Ps5BusyError",
    "Ps5Client",
    "Ps5ConnectionError",
    "Ps5Error",
    "Ps5ProtocolError",
    "Ps5RegistrationError",
    "Ps5ScanRangeError",
    "Registration",
    "account_id_to_base64",
    "async_discover_broadcast",
    "async_register",
    "async_scan_subnet",
    "async_search",
    "async_standby",
    "async_wait_for_state",
    "async_wake",
    "async_wake_and_wait",
    "parse_broadcast_addresses",
    "parse_scan_network",
]
