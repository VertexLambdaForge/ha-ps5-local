"""DDP (device discovery protocol): unicast status query and wake-up.

Protocol details (message formats, constants, error codes) follow playactor
(https://github.com/dhleong/playactor, ISC license, Copyright (c) Daniel Leong); see
THIRD_PARTY_NOTICES.md.

DDP is a tiny HTTP-like text protocol over UDP. Everything here is unicast to a
known IP, so it works across VLANs without broadcast.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import math
import re
import unicodedata

from .crypto import is_hex
from .errors import Ps5ConnectionError, Ps5ProtocolError
from .models import HostState, HostStatus

_LOGGER = logging.getLogger(__name__)

DDP_PORT = 9302
DDP_VERSION = "00030010"  # PS5
DEFAULT_TIMEOUT = 2.0

_DIGITS = re.compile(r"[0-9]+")
_HEX = re.compile(r"[0-9A-Fa-f]+")
# A real DDP answer is about 300 bytes; anything much bigger is not a console and is dropped
# before parsing, so a flood of large datagrams costs the event loop almost nothing.
MAX_DATAGRAM_BYTES = 4096
_STATUS_LINE = re.compile(r"^HTTP/1\.1 (?P<code>[0-9]{3})(?: (?P<text>.*))?$")
_CODE_ON = 200
_CODE_STANDBY = 620


def require_ipv4(host: str) -> str:
    """Return ``host`` if it is a canonical IPv4 address, else raise :class:`Ps5ConnectionError`.

    The protocol helpers match answers by source address, so a hostname or a non-canonical
    address would make a console that does answer look silent (``OFF``).
    """
    try:
        if str(ipaddress.IPv4Address(host)) == host:
            return host
    except ValueError:
        pass
    raise Ps5ConnectionError("the console address must be an IPv4 address such as 192.0.2.10")


def check_timeout(timeout: float) -> float:
    """Reject timeouts that would make a polling loop run forever (``nan``, ``inf``, < 0)."""
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout must be a finite number of seconds, 0 or more")
    return timeout


def build_search() -> bytes:
    """Build a DDP SRCH message."""
    return f"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:{DDP_VERSION}\n".encode()


def format_credential(regist_key: str) -> str:
    """Convert the console's ``PS5-RegistKey`` into the decimal WAKEUP ``user-credential``.

    The console sends the key as hex of an ASCII hex string (zero padded). The wake-up
    credential is that inner hex string read as a number, in decimal.
    """
    key = regist_key.strip()
    if not is_hex(key):
        raise ValueError("registration key has an unexpected format")
    try:
        inner = bytes.fromhex(key).rstrip(b"\x00").decode("ascii")
    except (ValueError, UnicodeDecodeError) as err:
        raise ValueError("registration key has an unexpected format") from err
    if _HEX.fullmatch(inner) is None:
        raise ValueError("registration key has an unexpected format")
    return str(int(inner, 16))


def build_wakeup(credential: str) -> bytes:
    """Build a DDP WAKEUP message from a decimal ``user-credential``."""
    if _DIGITS.fullmatch(credential) is None:
        raise ValueError("credential must be a decimal string")
    return (
        "WAKEUP * HTTP/1.1\n"
        "client-type:vr\n"
        "auth-type:R\n"
        "model:w\n"
        "app-type:r\n"
        f"user-credential:{credential}\n"
        f"device-discovery-protocol-version:{DDP_VERSION}\n"
    ).encode()


_HOST_ID = re.compile(r"[0-9A-F]{1,32}")
_VERSION = re.compile(r"[0-9]{1,16}")
_MAX_RAW_VALUE = 256
_MAX_RAW_KEYS = 32
_JOINERS = frozenset("\u200c\u200d")


def clean_text(value: str, limit: int = 64) -> str:
    """Make a string from the network safe to show and log.

    Drops control and format characters (bidi overrides, invisible tags) and line/paragraph
    separators, and cuts the result to ``limit``. Zero-width (non-)joiners are kept: Persian
    and Indic names and composed emoji need them, and they cannot reorder text. It does NOT
    escape markdown: callers that render the text as markdown must escape it.
    """
    kept = "".join(
        ch
        for ch in value[: limit * 4]  # bound the work on hostile input before the slow part
        if ch in _JOINERS
        or (unicodedata.category(ch)[0] != "C" and unicodedata.category(ch) not in ("Zl", "Zp"))
    )
    return kept.strip()[:limit]


def _is_port(value: str) -> bool:
    return _DIGITS.fullmatch(value) is not None and int(value) <= 65535


def parse_response(data: bytes) -> HostStatus:
    """Parse a DDP response into a :class:`HostStatus`.

    Raises :class:`Ps5ProtocolError` if the payload is not a DDP response.
    """
    if len(data) > MAX_DATAGRAM_BYTES:
        raise Ps5ProtocolError("DDP response is too large")
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as err:
        raise Ps5ProtocolError("DDP response is not valid UTF-8") from err

    lines = text.replace("\r\n", "\n").split("\n")
    match = _STATUS_LINE.match(lines[0].strip())
    if match is None:
        raise Ps5ProtocolError("DDP response has no HTTP status line")

    code = int(match["code"])
    if code == _CODE_ON:
        state = HostState.ON
    elif code == _CODE_STANDBY:
        state = HostState.STANDBY
    else:
        raise Ps5ProtocolError(f"unexpected DDP status code {code}")

    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep and len(headers) < _MAX_RAW_KEYS:
            headers[clean_text(key, 48).lower()] = clean_text(value, _MAX_RAW_VALUE)

    def pick(name: str, limit: int = 64) -> str | None:
        return clean_text(headers[name], limit) or None if name in headers else None

    def matching(name: str, pattern: re.Pattern[str]) -> str | None:
        value = headers.get(name)
        return value if value is not None and pattern.fullmatch(value) else None

    # One spelling everywhere: callers compare it with stored IDs and use it as a unique ID.
    host_id = headers.get("host-id")
    if host_id is not None:
        headers["host-id"] = host_id.upper()

    port = headers.get("host-request-port")
    return HostStatus(
        state=state,
        host_id=matching("host-id", _HOST_ID),
        host_name=pick("host-name"),
        host_type=pick("host-type", 16),
        host_request_port=int(port) if port and _is_port(port) else None,
        system_version=matching("system-version", _VERSION),
        protocol_version=matching("device-discovery-protocol-version", _VERSION),
        running_app_titleid=pick("running-app-titleid", 32),
        running_app_name=pick("running-app-name", 128),
        raw=headers,
    )


class _OneShot(asyncio.DatagramProtocol):
    """Collect the first datagram received from the target host."""

    def __init__(self, host: str) -> None:
        self._host = host
        self.future: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if addr[0] != self._host or self.future.done():
            return
        if not data.startswith(b"HTTP/1."):
            # The console can emit unrelated datagrams while changing power state.
            _LOGGER.debug("ignoring non-DDP datagram (%d bytes): %r", len(data), data[:60])
            return
        self.future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.future.done():
            self.future.set_exception(exc)


async def async_search(
    host: str, *, port: int = DDP_PORT, timeout: float = DEFAULT_TIMEOUT
) -> HostStatus:
    """Query the console state by unicast SRCH.

    Returns ``HostStatus`` with state ``OFF`` if the console does not answer within
    ``timeout``. Raises :class:`Ps5ConnectionError` on socket errors and
    :class:`Ps5ProtocolError` on garbage replies. ``host`` must be an IPv4 address.
    """
    require_ipv4(host)
    check_timeout(timeout)
    loop = asyncio.get_running_loop()
    try:
        transport, protocol = await loop.create_datagram_endpoint(
            lambda: _OneShot(host), remote_addr=(host, port)
        )
    except OSError as err:
        raise Ps5ConnectionError(
            f"cannot open the UDP socket: {err.strerror or type(err).__name__}"
        ) from err
    try:
        transport.sendto(build_search())
        try:
            data = await asyncio.wait_for(protocol.future, timeout)
        except TimeoutError:
            return HostStatus.off()
        except OSError:
            # ICMP unreachable and similar: treat as "not there", don't spam errors.
            return HostStatus.off()
        return parse_response(data)
    finally:
        transport.close()


async def async_wake(host: str, regist_key: str, *, port: int = DDP_PORT) -> None:
    """Send a WAKEUP message. Fire-and-forget: poll :func:`async_search` afterwards."""
    require_ipv4(host)
    credential = format_credential(regist_key)
    loop = asyncio.get_running_loop()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=(host, port)
        )
    except OSError as err:
        raise Ps5ConnectionError(
            f"cannot open the UDP socket: {err.strerror or type(err).__name__}"
        ) from err
    try:
        transport.sendto(build_wakeup(credential))
    finally:
        transport.close()


async def async_wait_for_state(
    host: str,
    wanted: HostState,
    *,
    port: int = DDP_PORT,
    timeout: float = 30.0,
    interval: float = 1.0,
) -> HostStatus:
    """Poll DDP until the console reaches ``wanted`` or ``timeout`` elapses.

    Returns the last status seen (check ``.state`` to know whether it succeeded). The call
    ends at ``timeout``: each query and pause is cut to the time left.
    """
    require_ipv4(host)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + check_timeout(timeout)
    status = HostStatus.off()
    while True:
        status = await _poll(host, port, deadline - loop.time())
        remaining = deadline - loop.time()
        if status.state is wanted or remaining <= 0:
            return status
        await asyncio.sleep(min(interval, remaining))


async def _poll(host: str, port: int, remaining: float) -> HostStatus:
    """One status query inside a waiting loop: transient failures count as no answer."""
    try:
        return await async_search(
            host, port=port, timeout=min(DEFAULT_TIMEOUT, max(0.1, remaining))
        )
    except (Ps5ProtocolError, Ps5ConnectionError) as err:
        # A stray datagram, or the network briefly unreachable while an interface or route is
        # renewed: neither means the command failed, so keep waiting.
        _LOGGER.debug("transient DDP error while waiting: %s", err)
        return HostStatus.off()


async def async_wake_and_wait(
    host: str,
    regist_key: str,
    *,
    port: int = DDP_PORT,
    timeout: float = 45.0,
    resend_interval: float = 3.0,
    poll_interval: float = 1.0,
) -> HostStatus:
    """Wake the console and wait until it is on, re-sending WAKEUP while it is not.

    The console can ignore a WAKEUP sent right after entering standby, so the message is
    repeated every ``resend_interval`` seconds. Returns the last status seen. The call ends
    at ``timeout``. Raises :class:`ValueError` if ``regist_key`` cannot be used.
    """
    require_ipv4(host)
    format_credential(regist_key)  # fail before the loop, not inside it
    loop = asyncio.get_running_loop()
    deadline = loop.time() + check_timeout(timeout)
    next_wake = loop.time()
    status = HostStatus.off()
    while True:
        if loop.time() >= next_wake:
            try:
                await async_wake(host, regist_key, port=port)
            except Ps5ConnectionError as err:
                _LOGGER.debug("could not send WAKEUP, retrying: %s", err)
            next_wake = loop.time() + resend_interval
        status = await _poll(host, port, deadline - loop.time())
        remaining = deadline - loop.time()
        if status.state is HostState.ON or remaining <= 0:
            return status
        await asyncio.sleep(min(poll_interval, remaining))
