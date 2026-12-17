"""Tiny asyncio HTTP/1.1 client for the console's Remote Play endpoint (TCP 9295).

The console speaks a quirky HTTP: binary bodies, custom ``RP-*`` headers, and the control
connection must be kept open after a ``Content-Length: 0`` response. A purpose-built client
is simpler and more predictable than bending a general-purpose one.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from .errors import Ps5ConnectionError, Ps5ProtocolError

REST_PORT = 9295
USER_AGENT = "remoteplay Windows"
_MAX_HEADER_BYTES = 16 * 1024
_MAX_BODY_BYTES = 64 * 1024
# Bounded on purpose: int() of a 4300+ digit string raises ValueError, not Ps5Error.
_STATUS = re.compile(r"[0-9]{3}")
_LENGTH = re.compile(r"[0-9]{1,9}")


class ConnectRefusedError(Ps5ConnectionError):
    """TCP connect was refused (nothing listening yet)."""


_REASON = re.compile(r"[0-9a-f]{8}")


def reason_code(headers: dict[str, str]) -> str:
    """The ``RP-Application-Reason`` code, or ``""``; anything that is not 8 hex digits is
    replaced by ``"invalid"`` so a hostile console cannot inject text into messages or logs."""
    value = headers.get("rp-application-reason", "").strip().lower()
    if not value:
        return ""
    return value if _REASON.fullmatch(value) else "invalid"


@dataclass(slots=True)
class HttpResponse:
    status: int
    reason: str
    headers: dict[str, str]  # lower-cased names
    body: bytes
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    def close(self) -> None:
        self.writer.close()


async def http_request(
    host: str,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    port: int = REST_PORT,
    timeout: float = 10.0,
    keep_open: bool = False,
) -> HttpResponse:
    """Send one request and read the response head (and body, if any).

    When ``keep_open`` is false the connection is closed before returning. Otherwise the
    caller owns ``response.writer`` and must close it.
    """
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, port)
            try:
                head = [f"{method} {path} HTTP/1.1", f"HOST: {host}:{port}"]
                head.append(f"User-Agent: {USER_AGENT}")
                head.append("Connection: close" if not keep_open else "Connection: keep-alive")
                head.append(f"Content-Length: {len(body)}")
                for key, value in (headers or {}).items():
                    head.append(f"{key}: {value}")
                writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + body)
                await writer.drain()
                response = await _read_response(reader, writer)
            except BaseException:
                writer.close()
                raise
    except TimeoutError as err:
        raise Ps5ConnectionError("timeout talking to the console") from err
    except ConnectionRefusedError as err:
        raise ConnectRefusedError(f"connection refused by the console ({path})") from err
    except OSError as err:
        raise Ps5ConnectionError(
            f"cannot reach the console ({path}): {err.strerror or type(err).__name__}"
        ) from err

    if not keep_open:
        response.close()
    return response


async def _read_response(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> HttpResponse:
    try:
        raw_head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as err:
        raise Ps5ProtocolError("connection closed before the HTTP response head") from err
    except (asyncio.LimitOverrunError, ValueError) as err:
        raise Ps5ProtocolError("HTTP response head too large") from err
    if len(raw_head) > _MAX_HEADER_BYTES:
        raise Ps5ProtocolError("HTTP response head too large")

    lines = raw_head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/") or _STATUS.fullmatch(parts[1]) is None:
        raise Ps5ProtocolError("malformed HTTP status line")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()

    length_text = headers.get("content-length", "0")
    body = b""
    if _LENGTH.fullmatch(length_text) is None:
        raise Ps5ProtocolError("malformed Content-Length")
    length = int(length_text)
    if length > _MAX_BODY_BYTES:
        raise Ps5ProtocolError("HTTP response body too large")
    if length > 0:
        try:
            body = await reader.readexactly(length)
        except asyncio.IncompleteReadError as err:
            raise Ps5ProtocolError("truncated HTTP response body") from err
    return HttpResponse(
        status=int(parts[1]),
        reason=parts[2] if len(parts) > 2 else "",
        headers=headers,
        body=body,
        reader=reader,
        writer=writer,
    )
