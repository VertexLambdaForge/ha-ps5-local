"""Console discovery: a unicast subnet scan and a broadcast search.

Broadcast and DHCP do not cross VLANs, but unicast UDP to port 9302 does (when the firewall
allows it). The scan sends one small packet per address of a range, at a controlled rate,
from a single UDP socket, and collects the answers. It is meant for the user's own network
only: only private IPv4 ranges of at most 1024 addresses are accepted.

The broadcast search (:func:`async_discover_broadcast`) needs no address at all, but only
reaches the consoles in the same network segment as the caller.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import math
import socket
from collections.abc import Awaitable, Callable, Iterable

from .ddp import DDP_PORT, build_search, parse_response
from .errors import Ps5ConnectionError, Ps5Error, Ps5ProtocolError
from .models import DiscoveredConsole

_LOGGER = logging.getLogger(__name__)

HOST_TYPE_PS5 = "PS5"
MAX_SCAN_ADDRESSES = 1024  # a /22
DEFAULT_SCAN_TIMEOUT = 2.0  # seconds to keep listening after the last packet
DEFAULT_SCAN_RATE = 250  # packets per second, at most
BURSTS_PER_SECOND = 10  # packets go out in small bursts with a pause between them

MAX_BROADCAST_ADDRESSES = 16  # one per interface is plenty
MAX_RESULTS = 32  # a flood of fake consoles must not grow without limit
DEFAULT_BROADCAST_TIMEOUT = 2.0  # seconds to listen after sending

# Ranges a scan may target: RFC 1918 private space, loopback (tests, local services) and the
# documentation ranges (used in examples). Link-local (169.254/16, which holds some cloud
# metadata endpoints), CGNAT, benchmarking and everything public are refused.
_ALLOWED_NETWORKS = tuple(
    ipaddress.IPv4Network(net)
    for net in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
    )
)


class Ps5ScanRangeError(Ps5Error, ValueError):
    """The requested range is malformed, not private IPv4, or too large."""


class Ps5BroadcastAddressError(Ps5Error, ValueError):
    """A broadcast address is malformed, not usable, or there are too many of them."""


def parse_scan_network(cidr: str) -> ipaddress.IPv4Network:
    """Validate a range to scan and return it.

    Accepts a private IPv4 network of at most :data:`MAX_SCAN_ADDRESSES` addresses (host bits
    are tolerated, so ``192.0.2.7/24`` means ``192.0.2.0/24``). Raises
    :class:`Ps5ScanRangeError` (a :class:`ValueError`) otherwise.
    """
    try:
        network = ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError as err:
        raise Ps5ScanRangeError(f"not a valid network: {cidr!r}") from err
    if not isinstance(network, ipaddress.IPv4Network):
        raise Ps5ScanRangeError("only IPv4 networks can be scanned")
    if not any(network.subnet_of(allowed) for allowed in _ALLOWED_NETWORKS):
        raise Ps5ScanRangeError(
            "only private IPv4 networks (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16) can be scanned"
        )
    if network.num_addresses > MAX_SCAN_ADDRESSES:
        raise Ps5ScanRangeError(
            f"the range has {network.num_addresses} addresses; the maximum is {MAX_SCAN_ADDRESSES}"
            " (use /22 or smaller)"
        )
    return network


def burst_size(rate: float) -> int:
    """Packets per burst for a rate in packets per second (at least 1)."""
    return max(1, int(rate // BURSTS_PER_SECOND))


async def send_paced(
    send: Callable[[str], None],
    addresses: Iterable[str],
    *,
    rate: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Call ``send`` for every address, in bursts, never exceeding ``rate`` packets per second.

    After each burst (except the last) it awaits ``sleep(burst_size / rate)``.
    """
    burst = burst_size(rate)
    pause = burst / rate
    in_burst = 0
    for address in addresses:
        if in_burst == burst:
            await sleep(pause)
            in_burst = 0
        send(address)
        in_burst += 1


class _Collector(asyncio.DatagramProtocol):
    """Collect DDP answers from the scanned addresses; first answer per ``host_id`` wins."""

    def __init__(self, scanned: frozenset[str]) -> None:
        self._scanned = scanned
        self.found: dict[str, DiscoveredConsole] = {}

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if addr[0] not in self._scanned or not data.startswith(b"HTTP/1."):
            return
        try:
            status = parse_response(data)
        except Ps5ProtocolError:
            _LOGGER.debug("ignoring invalid DDP answer from a scanned address")
            return
        if status.host_type != HOST_TYPE_PS5 or not status.host_id:
            return
        if status.host_id not in self.found and len(self.found) >= MAX_RESULTS:
            _LOGGER.debug("ignoring a response: %d consoles already found", MAX_RESULTS)
            return
        self.found.setdefault(status.host_id, DiscoveredConsole(address=addr[0], status=status))

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error during scan: %s", exc)  # e.g. ICMP unreachable: not fatal


async def async_scan_subnet(
    cidr: str,
    *,
    port: int = DDP_PORT,
    timeout: float = DEFAULT_SCAN_TIMEOUT,
    rate: float = DEFAULT_SCAN_RATE,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[DiscoveredConsole]:
    """Find the PS5 consoles inside a private IPv4 range.

    Sends a DDP ``SRCH`` to every host address of ``cidr`` (network and broadcast addresses
    are skipped) through one UDP socket, at most ``rate`` packets per second, then listens for
    ``timeout`` seconds after the last packet. Only answers from the scanned addresses that
    parse as DDP and report ``host-type: PS5`` are returned, one per ``host_id``, sorted by
    address. ``sleep`` is the pacing delay (replaceable in tests).

    Raises :class:`Ps5ScanRangeError` (a :class:`ValueError`) for an unacceptable range or
    parameters, and :class:`Ps5ConnectionError` if the socket cannot be opened.
    """
    network = parse_scan_network(cidr)
    if not (math.isfinite(rate) and rate >= 1 and math.isfinite(timeout) and timeout >= 0):
        raise Ps5ScanRangeError("rate must be at least 1 packet/s and timeout must not be negative")
    addresses = [str(ip) for ip in network.hosts()]
    collector = _Collector(frozenset(addresses))
    loop = asyncio.get_running_loop()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: collector, local_addr=("0.0.0.0", 0), family=socket.AF_INET
        )
    except OSError as err:
        raise Ps5ConnectionError(f"cannot open UDP socket for the scan: {err}") from err
    message = build_search()

    def send(address: str) -> None:
        transport.sendto(message, (address, port))

    try:
        await send_paced(send, addresses, rate=rate, sleep=sleep)
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    return sorted(collector.found.values(), key=lambda c: ipaddress.IPv4Address(c.address))


def parse_broadcast_addresses(
    addresses: Iterable[str | ipaddress.IPv4Address],
) -> list[str]:
    """Validate the broadcast addresses to search and return them sorted, without duplicates.

    Only IPv4 addresses are accepted (as text or :class:`ipaddress.IPv4Address`); the
    unspecified address and multicast addresses are refused, and so are more than
    :data:`MAX_BROADCAST_ADDRESSES` distinct addresses or none at all. Raises
    :class:`Ps5BroadcastAddressError` (a :class:`ValueError`) otherwise.
    """
    parsed: set[ipaddress.IPv4Address] = set()
    for item in addresses:
        try:
            address = ipaddress.IPv4Address(str(item).strip())
        except ValueError as err:
            raise Ps5BroadcastAddressError(f"not a valid IPv4 address: {str(item)!r}") from err
        if address.is_unspecified or address.is_multicast:
            raise Ps5BroadcastAddressError(f"not a usable broadcast address: {address}")
        parsed.add(address)
    if not parsed:
        raise Ps5BroadcastAddressError("no broadcast address given")
    if len(parsed) > MAX_BROADCAST_ADDRESSES:
        raise Ps5BroadcastAddressError(
            f"{len(parsed)} broadcast addresses given; the maximum is {MAX_BROADCAST_ADDRESSES}"
        )
    return [str(address) for address in sorted(parsed)]


class _BroadcastCollector(asyncio.DatagramProtocol):
    """Collect DDP answers from anywhere: broadcasts are answered from the console's own IP."""

    def __init__(self) -> None:
        self.found: dict[str, DiscoveredConsole] = {}

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not data.startswith(b"HTTP/1."):
            return  # also drops our own SRCH when the broadcast loops back
        try:
            status = parse_response(data)
        except Ps5ProtocolError:
            _LOGGER.debug("ignoring invalid DDP answer to the broadcast")
            return
        if status.host_type != HOST_TYPE_PS5 or not status.host_id:
            return
        if status.host_id not in self.found and len(self.found) >= MAX_RESULTS:
            _LOGGER.debug("ignoring a response: %d consoles already found", MAX_RESULTS)
            return
        self.found.setdefault(status.host_id, DiscoveredConsole(address=addr[0], status=status))

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error during the broadcast search: %s", exc)  # not fatal


async def async_discover_broadcast(
    addresses: Iterable[str | ipaddress.IPv4Address],
    *,
    port: int = DDP_PORT,
    timeout: float = DEFAULT_BROADCAST_TIMEOUT,
) -> list[DiscoveredConsole]:
    """Find the PS5 consoles that answer a DDP ``SRCH`` sent to broadcast addresses.

    ``addresses`` are IPv4 broadcast addresses, normally one per network interface (for
    example ``192.0.2.255``) and optionally ``255.255.255.255``. A broadcast does not cross
    VLANs or routers: only consoles in the same segment as the caller answer (use
    :func:`async_scan_subnet` for another VLAN). One UDP socket with ``SO_BROADCAST`` sends the
    search to every address (duplicates are sent once, at most
    :data:`MAX_BROADCAST_ADDRESSES`) and listens for ``timeout`` seconds.

    Unlike the scan, answers are not filtered by source address (a console answers from its
    own IP, not from the broadcast address). Datagrams that are not DDP, do not come from a
    PS5 or lack a ``host-id`` are ignored; the result has one entry per ``host_id`` (the
    first answer wins), sorted by address.

    Raises :class:`Ps5BroadcastAddressError` (a :class:`ValueError`) for unusable addresses or
    a negative timeout, and :class:`Ps5ConnectionError` if the socket cannot be opened.
    """
    targets = parse_broadcast_addresses(addresses)
    if not (math.isfinite(timeout) and timeout >= 0):
        raise Ps5BroadcastAddressError("timeout must not be negative")
    collector = _BroadcastCollector()
    loop = asyncio.get_running_loop()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: collector,
            local_addr=("0.0.0.0", 0),
            family=socket.AF_INET,
            allow_broadcast=True,  # sets SO_BROADCAST
        )
    except OSError as err:
        raise Ps5ConnectionError(f"cannot open UDP socket for the search: {err}") from err
    message = build_search()
    try:
        for target in targets:
            transport.sendto(message, (target, port))  # send errors arrive in error_received
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    return sorted(collector.found.values(), key=lambda c: ipaddress.IPv4Address(c.address))
