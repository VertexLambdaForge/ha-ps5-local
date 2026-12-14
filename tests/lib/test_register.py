"""Registration against a simulated console (fictitious keys and IDs)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest

from ps5local import register
from ps5local.crypto import create_registration_codec
from ps5local.errors import Ps5ConnectionError, Ps5ProtocolError, Ps5RegistrationError

from . import vectors

PIN = "13374201"
ACCOUNT = 66  # numeric ID -> "QgAAAAAAAAA="
REPLY = (
    "PS5-RegistKey:3132333435363738\r\n"
    "RP-Key:" + "ab" * 16 + "\r\n"
    "PS5-Nickname:TEST-PS5\r\n"
    "PS5-Mac:aabbccddeeff\r\n"
).encode()


class FakeConsole:
    """TCP registration endpoint plus the UDP ``SRC3``/``RES3`` probe, on one port number."""

    def __init__(self, *, reply: bytes | None = REPLY, status: int = 200, reason: str = "") -> None:
        self.reply = reply
        self.status = status
        self.reason = reason
        self.answer_probe = True
        self.request_plain: bytes | None = None
        self.probes = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = int(
            next(
                ln.split(":")[1]
                for ln in head.decode().split("\r\n")
                if ln.lower().startswith("content-length")
            )
        )
        body = await reader.readexactly(length)
        codec, _ = create_registration_codec(int(PIN), vectors.NONCE)
        self.request_plain = codec.decrypt(body[480:])
        if self.status != 200:
            extra = f"RP-Application-Reason: {self.reason}\r\n" if self.reason else ""
            writer.write(f"HTTP/1.1 {self.status} X\r\n{extra}Content-Length: 0\r\n\r\n".encode())
        else:
            payload = codec.encrypt(self.reply or b"")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(payload) + payload)
        await writer.drain()
        writer.close()


@contextlib.asynccontextmanager
async def _console(fake: FakeConsole) -> AsyncIterator[int]:
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    class _Udp(asyncio.DatagramProtocol):
        transport: asyncio.DatagramTransport

        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            self.transport = transport  # type: ignore[assignment]

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            if data == b"SRC3":
                fake.probes += 1
                if fake.answer_probe:
                    self.transport.sendto(b"RES3", addr)

    udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        _Udp, local_addr=("127.0.0.1", port)
    )
    try:
        yield port
    finally:
        udp.close()
        server.close()


async def _run(port: int, pin: str = PIN, account: int | str = ACCOUNT):
    return await register.async_register(
        "127.0.0.1", pin, account, port=port, local_port=0, timeout=2, nonce=vectors.NONCE
    )


async def test_register_success() -> None:
    fake = FakeConsole()
    async with _console(fake) as port:
        reg = await _run(port)
    assert reg.nickname == "TEST-PS5"
    assert reg.mac == "aabbccddeeff"
    assert reg.rp_key == "ab" * 16
    assert fake.probes == 1
    assert fake.request_plain is not None
    assert b"Np-AccountId: QgAAAAAAAAA=\r\n" in fake.request_plain


async def test_register_wrong_pin_reason_is_explained() -> None:
    fake = FakeConsole(status=403, reason="80108b09")
    async with _console(fake) as port:
        with pytest.raises(Ps5RegistrationError, match="invalid PIN"):
            await _run(port)


async def test_register_in_use_reason() -> None:
    fake = FakeConsole(status=403, reason="80108b10")
    async with _console(fake) as port:
        with pytest.raises(Ps5RegistrationError, match="already in use"):
            await _run(port)


async def test_register_garbage_answer_is_a_registration_error() -> None:
    fake = FakeConsole(reply=b"nothing useful here\r\n")
    async with _console(fake) as port:
        with pytest.raises(Ps5RegistrationError, match="no registration keys"):
            await _run(port)


async def test_register_malformed_keys_are_a_protocol_error() -> None:
    fake = FakeConsole(reply=b"PS5-RegistKey:3132\r\nRP-Key:abcd\r\n")
    async with _console(fake) as port:
        with pytest.raises(Ps5ProtocolError):
            await _run(port)


async def test_register_without_probe_answer_fails_with_a_hint() -> None:
    fake = FakeConsole()
    fake.answer_probe = False
    async with _console(fake) as port:
        with pytest.raises(Ps5ConnectionError, match="Link Device"):
            await register.async_register(
                "127.0.0.1", PIN, ACCOUNT, port=port, local_port=0, timeout=0.3
            )


@pytest.mark.parametrize("pin", ["", "1234567", "123456789", "abcdefgh", "1234 567"])
async def test_register_rejects_bad_pin_before_touching_the_network(pin: str) -> None:
    with pytest.raises(Ps5RegistrationError, match="8 digits"):
        await register.async_register("127.0.0.1", pin, ACCOUNT, port=1, local_port=0)


async def test_register_rejects_bad_account_id() -> None:
    with pytest.raises(Ps5RegistrationError):
        await register.async_register("127.0.0.1", PIN, "abc", port=1, local_port=0)
