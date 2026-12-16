"""Hostile or malformed network input must end in Ps5Error, never a raw exception."""

from __future__ import annotations

import asyncio
import base64
import contextlib
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest

from ps5local import _http, ddp, session
from ps5local.crypto import is_hex
from ps5local.errors import (
    Ps5AuthError,
    Ps5BusyError,
    Ps5ConnectionError,
    Ps5Error,
    Ps5ProtocolError,
)
from ps5local.register import account_id_to_base64


@contextlib.asynccontextmanager
async def _raw_server(payload: bytes, *, hang: bool = False) -> AsyncIterator[int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        if hang:
            await asyncio.sleep(5)
        else:
            writer.write(payload)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


# --- DDP -------------------------------------------------------------------------------------


def test_unicode_digits_in_port_do_not_raise() -> None:
    status = ddp.parse_response(b"HTTP/1.1 200 Ok\nhost-request-port:\xc2\xb2\n")
    assert status.host_request_port is None
    assert (
        ddp.parse_response(b"HTTP/1.1 200 Ok\nhost-request-port:99999\n").host_request_port is None
    )
    assert ddp.parse_response(b"HTTP/1.1 200 Ok\nhost-request-port:997\n").host_request_port == 997


@pytest.mark.parametrize(
    "line", [b"HTTP/1.1 \xc2\xb2\xc2\xb20 X", b"HTTP/1.1 2000 X", b"HTTP/1.1 ABC X"]
)
def test_non_ascii_status_code_is_a_protocol_error(line: bytes) -> None:
    with pytest.raises(Ps5ProtocolError):
        ddp.parse_response(line + b"\n")


@pytest.mark.parametrize("key", ["31\r\n32", "31 32", "", "abc", "zz", "٣١"])
def test_wake_credential_rejects_non_strict_hex(key: str) -> None:
    with pytest.raises(ValueError):
        ddp.format_credential(key)


def test_is_hex() -> None:
    assert is_hex("00ff") and is_hex("AB12")
    assert not is_hex("") and not is_hex("0") and not is_hex("31\r\n32") and not is_hex("g0")


@pytest.mark.parametrize("value", ["!!!!!!!!!!!=", "AAAA=", " "])
def test_base64_account_id_is_validated(value: str) -> None:
    with pytest.raises(ValueError):
        account_id_to_base64(value)


def test_valid_base64_account_id_passes() -> None:
    assert account_id_to_base64("QgAAAAAAAAA=") == "QgAAAAAAAAA="
    assert base64.b64decode(account_id_to_base64(7)) == (7).to_bytes(8, "little")


# --- HTTP ------------------------------------------------------------------------------------

BAD_RESPONSES = {
    "no head terminator, huge": b"HTTP/1.1 200 OK\r\n" + b"X: " + b"a" * (70 * 1024),
    "closed before head": b"HTTP/1.1 200 OK\r\n",
    "malformed status line": b"garbage\r\n\r\n",
    "unicode status code": "HTTP/1.1 ²00 X\r\n\r\n".encode(),
    "unicode content-length": "HTTP/1.1 200 OK\r\nContent-Length: ²\r\n\r\n".encode(),
    "negative content-length": b"HTTP/1.1 200 OK\r\nContent-Length: -1\r\n\r\n",
    "content-length too large": b"HTTP/1.1 200 OK\r\nContent-Length: 99999999\r\n\r\n",
    "truncated body": b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\nshort",
    # int() refuses more than 4300 digits with ValueError, which is not a Ps5Error.
    "content-length with 5000 digits": b"HTTP/1.1 200 OK\r\nContent-Length: "
    + b"0" * 5000
    + b"\r\n\r\n",
    "status code with 5000 digits": b"HTTP/1.1 " + b"2" * 5000 + b" OK\r\n\r\n",
    "four-digit status code": b"HTTP/1.1 2000 OK\r\n\r\n",
}


@pytest.mark.parametrize("case", list(BAD_RESPONSES))
async def test_malformed_http_is_a_protocol_error(case: str) -> None:
    async with _raw_server(BAD_RESPONSES[case]) as port:
        with pytest.raises(Ps5ProtocolError):
            await _http.http_request("127.0.0.1", "/x", port=port, timeout=2)


async def test_http_timeout_is_a_connection_error() -> None:
    async with _raw_server(b"", hang=True) as port:
        with pytest.raises(Ps5ConnectionError):
            await _http.http_request("127.0.0.1", "/x", port=port, timeout=0.2)


async def test_http_refused_is_a_connect_refused_error() -> None:
    async with _raw_server(b"") as port:
        pass  # server closed: nothing listens on `port` now
    with pytest.raises(_http.ConnectRefusedError):
        await _http.http_request("127.0.0.1", "/x", port=port, timeout=1)


# --- session error mapping and handshake sanity -----------------------------------------------


def _resp(status: int, reason: str = "") -> _http.HttpResponse:
    headers = {"rp-application-reason": reason} if reason else {}
    return _http.HttpResponse(status, "X", headers, b"", cast(Any, None), cast(Any, None))


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [
        (403, "80108b10", Ps5BusyError),
        (403, "", Ps5BusyError),  # ambiguous: busy or half-open session
        (403, "80108b09", Ps5AuthError),
        (403, "80108b02", Ps5AuthError),
        (403, "80108b26", Ps5AuthError),  # measured: session init with an unknown RegistKey
        (401, "", Ps5AuthError),
        (404, "", Ps5AuthError),
        (403, "80108b11", Ps5ProtocolError),  # RP version mismatch is not a credentials problem
        (500, "80108b15", Ps5ProtocolError),  # Remote Play crash neither
        (403, "80108bff", Ps5ProtocolError),
        (500, "", Ps5ProtocolError),
    ],
)
def test_session_status_mapping(status: int, reason: str, expected: type[Ps5Error]) -> None:
    with pytest.raises(expected):
        session._raise_for_status(_resp(status, reason), "test")


def test_success_status_does_not_raise() -> None:
    session._raise_for_status(_resp(200), "test")


def test_error_status_and_reason_are_logged_at_debug(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("DEBUG", logger="ps5local.session"):
        with pytest.raises(Ps5Error):
            session._raise_for_status(_resp(403, "80108b09"), "session init")
    assert "HTTP 403 (reason 80108b09) during session init" in caplog.text


def test_success_status_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("DEBUG", logger="ps5local.session"):
        session._raise_for_status(_resp(200), "session init")
    assert caplog.text == ""


# --- strings from the console are untrusted (SEC-07) and results are bounded (SEC-08) -----------


def _ddp(*headers: str) -> bytes:
    return ("HTTP/1.1 200 Ok\n" + "\n".join(headers) + "\n").encode()


def test_console_strings_are_cleaned_and_capped() -> None:
    evil = "[click](https://evil.example)‮\x07​X" + "A" * 500
    status = ddp.parse_response(_ddp(f"host-name:{evil}", "host-id:AABBCCDDEEFF", "host-type:PS5"))
    assert status.host_name is not None
    assert len(status.host_name) <= 64
    assert not any(c in status.host_name for c in "‮\x07​")
    assert all(len(v) <= 256 for v in status.raw.values())


@pytest.mark.parametrize("bad", ["../../etc", "zz", "A" * 33, "AA BB", "12;rm", ""])
def test_host_id_must_be_hex(bad: str) -> None:
    assert ddp.parse_response(_ddp(f"host-id:{bad}")).host_id is None


def test_versions_must_be_numeric_and_short() -> None:
    status = ddp.parse_response(
        _ddp("system-version:13000001", "device-discovery-protocol-version:00030010")
    )
    assert status.system_version == "13000001" and status.protocol_version == "00030010"
    status = ddp.parse_response(
        _ddp("system-version:1.2.3", "device-discovery-protocol-version:x" * 3)
    )
    assert status.system_version is None and status.protocol_version is None


def test_header_flood_is_limited() -> None:
    many = [f"x-{i}:v" for i in range(500)]
    assert len(ddp.parse_response(_ddp(*many)).raw) <= 32


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("80108B26", "80108b26"),
        ("", ""),
        ("zz\n2026 forged log line", "invalid"),
        ("1234", "invalid"),
    ],
)
def test_reason_code_only_accepts_eight_hex_digits(value: str, expected: str) -> None:
    headers = {"rp-application-reason": value} if value != "" else {}
    assert _http.reason_code(headers) == expected


def test_error_messages_do_not_contain_addresses() -> None:
    import asyncio

    async def go() -> str:
        try:
            await _http.http_request("127.0.0.1", "/x", port=1, timeout=1)
        except Ps5ConnectionError as err:
            return str(err)
        return ""

    message = asyncio.run(go())
    assert message and "127.0.0.1" not in message and ":1" not in message
