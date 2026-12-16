"""One-time registration (pairing) of this client with a PS5.

Protocol details (message formats, constants, error codes) follow playactor
(https://github.com/dhleong/playactor, ISC license, Copyright (c) Daniel Leong); see
THIRD_PARTY_NOTICES.md.

On the console: Settings > System > Remote Play > Link Device shows an 8-digit PIN.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re

from . import _http
from .crypto import NONCE_LENGTH, RP_VERSION, CfbCodec, create_registration_codec, is_hex
from .ddp import clean_text, format_credential, require_ipv4
from .errors import Ps5ConnectionError, Ps5ProtocolError, Ps5RegistrationError
from .models import Registration

_LOGGER = logging.getLogger(__name__)

REGISTER_PATH = "/sie/ps5/rp/sess/rgst"
_CLIENT_TYPE = "dabfa2ec873de5839bee8d3f4c0239c4282c07c25c6077a2931afcf0adc0d34f"
_PIN_RE = re.compile(r"[0-9]{8}")
_MAC_RE = re.compile(r"[0-9A-Fa-f]{2}(?:[:-]?[0-9A-Fa-f]{2}){5}")

# Console reasons in the ``RP-Application-Reason`` header of a failed request.
_REASONS = {
    "80108b09": "registration failed, probably an invalid PIN",
    "80108b02": "invalid PSN account ID",
    "80108b10": "Remote Play is already in use",
    "80108b15": "Remote Play on the console crashed",
    "80108b11": "RP-Version mismatch",
}


def account_id_to_base64(account_id: int | str) -> str:
    """Convert the numeric PSN account ID into the base64 form the console expects.

    The numeric ID is encoded as 8 little-endian bytes. A value that already looks like
    base64 (12 chars ending in ``=``) is returned unchanged.
    """
    if isinstance(account_id, str):
        text = account_id.strip()
        if len(text) == 12 and text.endswith("="):
            try:
                raw = base64.b64decode(text, validate=True)
                if len(raw) == 8 and raw != bytes(8):
                    return text
            except ValueError:
                pass
            raise ValueError("account ID is not valid base64 of 8 bytes")
        if re.fullmatch(r"[0-9]+", text) is None:
            raise ValueError("account ID must be numeric or 12-char base64")
        account_id = int(text)
    if isinstance(account_id, bool) or not 0 < account_id < 2**64:
        raise ValueError("account ID out of range")
    return base64.b64encode(account_id.to_bytes(8, "little")).decode()


def build_payload(
    pin: int, account_id_b64: str, nonce: bytes | None = None
) -> tuple[bytes, CfbCodec]:
    """Build the registration request body. Returns ``(body, codec)``.

    The codec is needed afterwards to decrypt the console's answer.
    """
    codec, preface = create_registration_codec(pin, nonce)
    record = f"Client-Type: {_CLIENT_TYPE}\r\nNp-AccountId: {account_id_b64}\r\n".encode()
    return preface + codec.encrypt(record), codec


def parse_record(data: bytes) -> dict[str, str]:
    """Parse ``Key: value`` lines separated by CRLF."""
    out: dict[str, str] = {}
    for line in data.decode("utf-8", errors="replace").split("\r\n"):
        key, sep, value = line.partition(":")
        if sep and value.strip():
            out[key.strip()] = value.strip()
    return out


async def _announce(host: str, port: int, local_port: int, timeout: float) -> None:
    """Send the ``SRC3`` probe from UDP 9295 and wait for ``RES3``.

    The console rejects registration requests unless it has just seen this probe.
    """
    loop = asyncio.get_running_loop()
    got: asyncio.Future[None] = loop.create_future()

    class _Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            if addr[0] == host and data.startswith(b"RES3") and not got.done():
                got.set_result(None)

    try:
        transport, _ = await loop.create_datagram_endpoint(
            _Proto, local_addr=("0.0.0.0", local_port), remote_addr=(host, port)
        )
    except OSError as err:
        raise Ps5ConnectionError(f"cannot bind UDP {local_port} for the probe: {err}") from err
    try:
        transport.sendto(b"SRC3")
        try:
            await asyncio.wait_for(got, timeout)
        except TimeoutError as err:
            raise Ps5ConnectionError(
                "console did not answer the registration probe; open "
                "Settings > System > Remote Play > Link Device on the console first"
            ) from err
    finally:
        transport.close()
    await asyncio.sleep(0.1)  # the console needs a moment before accepting the request


async def async_register(
    host: str,
    pin: str,
    account_id: int | str,
    *,
    port: int = _http.REST_PORT,
    local_port: int = _http.REST_PORT,
    timeout: float = 15.0,
    nonce: bytes | None = None,
) -> Registration:
    """Register with the console at ``host`` and return the credentials to store.

    ``port`` is the console's Remote Play port (TCP for the request, UDP for the probe);
    ``local_port`` is the UDP port the probe is sent from (the console expects 9295).
    ``nonce`` is for tests only.
    """
    require_ipv4(host)
    if not isinstance(pin, str) or _PIN_RE.fullmatch(pin) is None:
        raise Ps5RegistrationError("the PIN must be exactly 8 digits")
    try:
        account_b64 = account_id_to_base64(account_id)
    except ValueError as err:
        raise Ps5RegistrationError(str(err)) from err

    await _announce(host, port, local_port, timeout)
    body, codec = build_payload(int(pin), account_b64, nonce)
    response = await _http.http_request(
        host,
        REGISTER_PATH,
        method="POST",
        headers={"RP-Version": RP_VERSION},
        body=body,
        port=port,
        timeout=timeout,
    )
    if response.status >= 300:
        code = _http.reason_code(response.headers)
        reason = _REASONS.get(code, f"error {code}" if code else "no reason given")
        raise Ps5RegistrationError(
            f"console rejected the registration (HTTP {response.status}: {reason})"
        )

    fields = parse_record(codec.decrypt(response.body))
    return _registration_from_fields(fields)


def _registration_from_fields(fields: dict[str, str]) -> Registration:
    regist_key = fields.get("PS5-RegistKey")
    rp_key = fields.get("RP-Key")
    if not regist_key or not rp_key:
        raise Ps5RegistrationError("the console's answer has no registration keys (wrong PIN?)")
    if (
        len(rp_key) != 2 * NONCE_LENGTH
        or not is_hex(rp_key)
        or not is_hex(regist_key)
        or len(regist_key) > 2 * NONCE_LENGTH  # the session handshake takes at most 16 bytes
    ):
        raise Ps5ProtocolError("the console returned malformed keys")
    try:
        format_credential(regist_key)  # what WAKEUP needs: refuse a key that cannot wake
    except ValueError as err:
        raise Ps5ProtocolError("the console returned malformed keys") from err
    # Text from the console: it ends up in titles, logs and the terminal.
    mac = fields.get("PS5-Mac")
    return Registration(
        regist_key=regist_key,
        rp_key=rp_key,
        mac=mac if mac is not None and _MAC_RE.fullmatch(mac) else None,
        nickname=clean_text(fields.get("PS5-Nickname") or "") or None,
    )
