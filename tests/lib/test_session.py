"""Standby flow against a fake console that speaks the same handshake (fictitious keys)."""

from __future__ import annotations

import asyncio
import base64

import pytest

from ps5local import session
from ps5local.crypto import SessionCrypto
from ps5local.errors import Ps5AuthError, Ps5BusyError
from ps5local.models import Registration

REG = Registration(
    regist_key="3132333435363738", rp_key="ab" * 16, nickname="T"
)  # 8 bytes, like the console
SERVER_NONCE = bytes(range(100, 116))


class FakeConsole:
    def __init__(self, init_status: int = 200, reason: str = "") -> None:
        self.init_status = init_status
        self.reason = reason
        self.standby_received = asyncio.Event()
        self.rp_auth_plain: bytes | None = None
        self.header_plain: dict[str, bytes] = {}
        self.packet = b""

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        crypto = SessionCrypto(bytes.fromhex(REG.rp_key), SERVER_NONCE)
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            headers = {k.lower(): v for k, _, v in (ln.partition(": ") for ln in lines[1:] if ln)}
            if "/init" in lines[0]:
                if self.init_status != 200:
                    reason = f"RP-Application-Reason: {self.reason}\r\n" if self.reason else ""
                    head = f"HTTP/1.1 {self.init_status} X\r\nContent-Length: 0\r\n{reason}\r\n"
                    writer.write(head.encode())
                else:
                    nonce = base64.b64encode(SERVER_NONCE).decode()
                    head = f"HTTP/1.1 200 OK\r\nRP-Nonce: {nonce}\r\nContent-Length: 0\r\n\r\n"
                    writer.write(head.encode())
                await writer.drain()
                writer.close()
                return
            # control handshake: decrypt RP-Auth with counter 0 and check it
            # every encrypted header consumes one counter value: decrypt in the order sent
            self.rp_auth_plain = crypto.decrypt(base64.b64decode(headers["rp-auth"]))
            for name in ("rp-did", "rp-ostype", "rp-startbitrate", "rp-streamingtype"):
                self.header_plain[name] = crypto.decrypt(base64.b64decode(headers[name]))
            writer.write(b"HTTP/1.1 200 OK\r\nRP-Server-Type: AAAA\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            self.packet = await reader.readexactly(8)
            self.standby_received.set()
            writer.close()
            return


async def _serve(fake: FakeConsole):
    # Both init and control come on separate connections to the same port.
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_standby_sends_unencrypted_packet_after_handshake() -> None:
    fake = FakeConsole()
    server, port = await _serve(fake)
    try:
        await session.async_standby("127.0.0.1", REG, port=port, timeout=3)
        await asyncio.wait_for(fake.standby_received.wait(), 2)
    finally:
        server.close()
    assert fake.packet == b"\x00\x00\x00\x00\x00\x50\x00\x00"
    assert fake.rp_auth_plain == bytes.fromhex(REG.regist_key).ljust(16, b"\x00")  # padded to 16
    assert fake.header_plain["rp-did"] == session._DID_PREFIX + bytes(16) + session._DID_SUFFIX
    assert fake.header_plain["rp-ostype"] == b"Win10.0.0"
    assert fake.header_plain["rp-startbitrate"] == bytes(4)
    assert fake.header_plain["rp-streamingtype"] == b"\x01\x00\x00\x00"


async def test_standby_busy_maps_to_busy_error() -> None:
    fake = FakeConsole(init_status=403, reason="80108b10")
    server, port = await _serve(fake)
    try:
        with pytest.raises(Ps5BusyError):
            await session.async_standby("127.0.0.1", REG, port=port, timeout=3)
    finally:
        server.close()


async def test_standby_revoked_maps_to_auth_error() -> None:
    fake = FakeConsole(init_status=403, reason="80108b09")
    server, port = await _serve(fake)
    try:
        with pytest.raises(Ps5AuthError):
            await session.async_standby("127.0.0.1", REG, port=port, timeout=3)
    finally:
        server.close()


async def test_standby_rejects_malformed_registration() -> None:
    bad = Registration(regist_key="zz", rp_key="ab" * 16)
    with pytest.raises(Ps5AuthError):
        await session.async_standby("127.0.0.1", bad, port=1, timeout=1)


async def test_control_connect_is_retried_when_refused(monkeypatch) -> None:
    from ps5local import _http

    calls = {"n": 0}
    real = _http.http_request

    async def flaky(host, path, **kw):
        if path == session.CTRL_PATH:
            calls["n"] += 1
            if calls["n"] < 3:
                raise _http.ConnectRefusedError("refused")
        return await real(host, path, **kw)

    monkeypatch.setattr(_http, "http_request", flaky)
    monkeypatch.setattr(session, "_CTRL_CONNECT_DELAY", 0.01)
    fake = FakeConsole()
    server, port = await _serve(fake)
    try:
        await session.async_standby("127.0.0.1", REG, port=port, timeout=3)
        await asyncio.wait_for(fake.standby_received.wait(), 2)
    finally:
        server.close()
    assert calls["n"] == 3
