"""Short Remote Play control session, used to put the console in standby.

Protocol details (message formats, constants, error codes) follow playactor
(https://github.com/dhleong/playactor, ISC license, Copyright (c) Daniel Leong); see
THIRD_PARTY_NOTICES.md.

The console accepts the Standby command right after the control handshake, without the
login step and without any streaming (Takion) traffic, so only TCP 9295 is involved.
Flow follows playactor (ISC, Copyright Daniel Leong).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import struct

from . import _http
from .crypto import NONCE_LENGTH, RP_VERSION, SessionCrypto, is_hex
from .ddp import require_ipv4
from .errors import Ps5AuthError, Ps5BusyError, Ps5ProtocolError
from .models import Registration

_LOGGER = logging.getLogger(__name__)

INIT_PATH = "/sie/ps5/rp/sess/init"
CTRL_PATH = "/sie/ps5/rp/sess/ctrl"

_REASON_IN_USE = "80108b10"
# Reasons that mean "the console does not accept our credentials": registration failed, invalid
# account ID, and 80108b26, which is not in any public reference: measured on a PS5 as the
# answer to a session init with a RegistKey the console does not know, i.e. what a removed
# pairing looks like from the client side.
_AUTH_REASONS = {"80108b09", "80108b02", "80108b26"}
_PROTOCOL_REASONS = {
    "80108b11": "RP-Version mismatch",
    "80108b15": "Remote Play on the console crashed",
}
_DID_PREFIX = bytes([0x00, 0x18, 0x00, 0x00, 0x00, 0x07, 0x00, 0x40, 0x00, 0x80])
_DID_SUFFIX = bytes(6)
_OS_TYPE = b"Win10.0.0"
# Control packet header: u32 payload length, u16 type, u16 zero. Standby has no payload and
# the console expects it unencrypted.
_STANDBY_PACKET = struct.pack(">IHH", 0, 0x50, 0)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _raise_for_status(response: _http.HttpResponse, what: str) -> None:
    if response.status < 300:
        return
    reason = _http.reason_code(response.headers)
    # Only the status and the reason code (no keys, no addresses): it is how a revoked pairing,
    # a busy console and a half-open session can be told apart on a real console.
    _LOGGER.debug(
        "console answered HTTP %s (reason %s) during %s", response.status, reason or "none", what
    )
    # A 403 without a reason is ambiguous: another client, or a half-finished session of ours.
    # What the console answers for a *revoked* registration is not verified yet.
    if reason == _REASON_IN_USE or (response.status == 403 and not reason):
        raise Ps5BusyError("Remote Play is already in use on the console")
    if reason in _AUTH_REASONS or response.status in (401, 404):
        raise Ps5AuthError(f"console rejected the stored registration during {what}")
    if reason in _PROTOCOL_REASONS:
        raise Ps5ProtocolError(f"{_PROTOCOL_REASONS[reason]} during {what}")
    raise Ps5ProtocolError(
        f"unexpected HTTP {response.status} during {what} ({reason or 'no reason'})"
    )


_CTRL_CONNECT_ATTEMPTS = 6
_CTRL_CONNECT_DELAY = 0.5


async def _request_control(
    host: str, port: int, timeout: float, headers: dict[str, str]
) -> _http.HttpResponse:
    """Open the control connection, retrying while the console is still opening it.

    Right after session init the console may refuse the connection for a moment, longer
    when a game is running. Only refused/unreachable connects are retried: the session
    nonce is single-use, so a request that reached the console is never repeated.
    """
    for attempt in range(1, _CTRL_CONNECT_ATTEMPTS + 1):
        try:
            return await _http.http_request(
                host, CTRL_PATH, headers=headers, port=port, timeout=timeout, keep_open=True
            )
        except _http.ConnectRefusedError:
            if attempt == _CTRL_CONNECT_ATTEMPTS:
                raise
            _LOGGER.debug("control connect refused (attempt %d), retrying", attempt)
            await asyncio.sleep(_CTRL_CONNECT_DELAY)
    raise AssertionError("unreachable")  # pragma: no cover


async def _open_control(
    host: str, registration: Registration, port: int, timeout: float
) -> _http.HttpResponse:
    """Run session init + control handshake; the returned response owns the open socket."""
    if not (is_hex(registration.regist_key) and is_hex(registration.rp_key)):
        raise Ps5AuthError("stored registration is malformed")
    regist_bytes = bytes.fromhex(registration.regist_key)
    rp_key = bytes.fromhex(registration.rp_key)
    if len(regist_bytes) > NONCE_LENGTH or len(rp_key) != NONCE_LENGTH:
        raise Ps5AuthError("stored registration is malformed")

    init = await _http.http_request(
        host,
        INIT_PATH,
        headers={"RP-RegistKey": registration.regist_key, "RP-Version": RP_VERSION},
        port=port,
        timeout=timeout,
    )
    _raise_for_status(init, "session init")
    try:
        server_nonce = base64.b64decode(init.headers["rp-nonce"], validate=True)
    except (KeyError, ValueError) as err:
        raise Ps5ProtocolError("session init returned no valid nonce") from err
    if len(server_nonce) != NONCE_LENGTH:
        raise Ps5ProtocolError("session init returned a nonce of the wrong size")

    crypto = SessionCrypto(rp_key, server_nonce)
    # Order matters: every encrypted header consumes one counter value.
    rp_auth = _b64(crypto.encrypt(regist_bytes.ljust(NONCE_LENGTH, b"\x00")))
    rp_did = _b64(crypto.encrypt(_DID_PREFIX + bytes(16) + _DID_SUFFIX))
    rp_os = _b64(crypto.encrypt(_OS_TYPE))
    rp_bitrate = _b64(crypto.encrypt(bytes(4)))
    rp_streaming = _b64(crypto.encrypt(struct.pack("<i", 1)))

    ctrl = await _request_control(
        host,
        port,
        timeout,
        {
            "RP-Auth": rp_auth,
            "RP-Version": RP_VERSION,
            "RP-Did": rp_did,
            "RP-ControllerType": "3",
            "RP-ClientType": "11",
            "RP-OSType": rp_os,
            "RP-ConPath": "1",
            "RP-StartBitrate": rp_bitrate,
            "RP-StreamingType": rp_streaming,
        },
    )
    try:
        _raise_for_status(ctrl, "control handshake")
        if "rp-server-type" not in ctrl.headers:
            raise Ps5ProtocolError("control handshake returned no server type")
    except BaseException:
        ctrl.close()
        raise
    return ctrl


async def async_standby(
    host: str,
    registration: Registration,
    *,
    port: int = _http.REST_PORT,
    timeout: float = 10.0,
) -> None:
    """Ask the console to enter standby (rest mode).

    Returns once the command was sent; poll DDP to confirm. Raises
    :class:`Ps5BusyError` if another Remote Play client holds the session,
    :class:`Ps5AuthError` if the registration was revoked.
    """
    require_ipv4(host)
    ctrl = await _open_control(host, registration, port, timeout)
    try:
        ctrl.writer.write(_STANDBY_PACKET)
        await ctrl.writer.drain()
        # The console drops the connection once it starts shutting down; wait briefly so we
        # do not cut the packet off, but never block the caller for long.
        try:
            async with asyncio.timeout(2.0):
                while await ctrl.reader.read(1024):
                    pass
        except TimeoutError:
            pass
    except OSError as err:
        # A reset right after sending is the console going to sleep: not an error.
        _LOGGER.debug("control connection closed after standby: %s", err)
    finally:
        ctrl.close()
