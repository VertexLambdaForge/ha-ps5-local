"""DDP tests with a simulated console on a loopback UDP socket (fictitious data only)."""

from __future__ import annotations

import asyncio

import pytest

from ps5local import ddp
from ps5local.errors import Ps5ProtocolError
from ps5local.models import HostState

RESP_ON = (
    b"HTTP/1.1 200 Ok\n"
    b"host-id:AABBCCDDEEFF\n"
    b"host-type:PS5\n"
    b"host-name:TEST-PS5\n"
    b"host-request-port:997\n"
    b"device-discovery-protocol-version:00030010\n"
    b"system-version:13000001\n"
)
RESP_STANDBY = RESP_ON.replace(b"200 Ok", b"620 Server Standby")
RESP_GAME = RESP_ON + b"running-app-titleid:PPSA00000_00\nrunning-app-name:Fake Game\n"


class FakeConsole(asyncio.DatagramProtocol):
    """Answers SRCH with a canned response and records every datagram it receives."""

    def __init__(self, response: bytes | None) -> None:
        self.response = response
        self.received: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.received.append(data)
        if self.response is not None and data.startswith(b"SRCH"):
            assert self.transport is not None
            self.transport.sendto(self.response, addr)


async def _start(response: bytes | None) -> tuple[FakeConsole, int, asyncio.DatagramTransport]:
    loop = asyncio.get_running_loop()
    console = FakeConsole(response)
    transport, _ = await loop.create_datagram_endpoint(lambda: console, local_addr=("127.0.0.1", 0))
    return console, transport.get_extra_info("sockname")[1], transport


def test_parse_on() -> None:
    status = ddp.parse_response(RESP_ON)
    assert status.state is HostState.ON
    assert status.host_id == "AABBCCDDEEFF"
    assert status.host_type == "PS5"
    assert status.host_request_port == 997
    assert status.system_version == "13000001"
    assert status.running_app_titleid is None


def test_parse_standby_and_game() -> None:
    assert ddp.parse_response(RESP_STANDBY).state is HostState.STANDBY
    game = ddp.parse_response(RESP_GAME)
    assert game.running_app_name == "Fake Game"
    assert game.running_app_titleid == "PPSA00000_00"


@pytest.mark.parametrize("payload", [b"", b"garbage", b"HTTP/1.1 500 Nope\n", b"\xff\xfe"])
def test_parse_rejects_garbage(payload: bytes) -> None:
    with pytest.raises(Ps5ProtocolError):
        ddp.parse_response(payload)


def test_search_message() -> None:
    assert ddp.build_search() == (b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n")


def test_wakeup_message() -> None:
    msg = ddp.build_wakeup("255").decode()
    assert msg.startswith("WAKEUP * HTTP/1.1\n")
    assert "user-credential:255\n" in msg
    assert msg.endswith("device-discovery-protocol-version:00030010\n")
    with pytest.raises(ValueError):
        ddp.build_wakeup("1; DROP")


async def test_search_on() -> None:
    console, port, transport = await _start(RESP_ON)
    try:
        status = await ddp.async_search("127.0.0.1", port=port, timeout=1)
    finally:
        transport.close()
    assert status.state is HostState.ON
    assert console.received == [ddp.build_search()]


async def test_search_standby() -> None:
    _, port, transport = await _start(RESP_STANDBY)
    try:
        status = await ddp.async_search("127.0.0.1", port=port, timeout=1)
    finally:
        transport.close()
    assert status.state is HostState.STANDBY


async def test_search_timeout_means_off() -> None:
    _, port, transport = await _start(None)
    try:
        status = await ddp.async_search("127.0.0.1", port=port, timeout=0.2)
    finally:
        transport.close()
    assert status.state is HostState.OFF


async def test_search_port_closed_means_off() -> None:
    _, port, transport = await _start(None)
    transport.close()  # nothing listens now -> ICMP port unreachable
    status = await ddp.async_search("127.0.0.1", port=port, timeout=0.5)
    assert status.state is HostState.OFF


async def test_wake_sends_credential() -> None:
    console, port, transport = await _start(None)
    try:
        await ddp.async_wake("127.0.0.1", "30303030303030303030303030306666", port=port)
        await asyncio.sleep(0.05)
    finally:
        transport.close()
    assert len(console.received) == 1
    assert b"user-credential:255\n" in console.received[0]


async def test_wait_for_state_reaches_on() -> None:
    console, port, transport = await _start(RESP_STANDBY)
    loop = asyncio.get_running_loop()
    loop.call_later(0.3, lambda: setattr(console, "response", RESP_ON))
    try:
        status = await ddp.async_wait_for_state(
            "127.0.0.1", HostState.ON, port=port, timeout=3, interval=0.1
        )
    finally:
        transport.close()
    assert status.state is HostState.ON


async def test_search_ignores_non_ddp_datagrams() -> None:
    console, port, transport = await _start(None)

    async def reply_noise_then_real() -> None:
        await asyncio.sleep(0.05)
        assert console.transport is not None
        peer = console.last_peer
        console.transport.sendto(b"\x00\x01garbage", peer)
        console.transport.sendto(RESP_STANDBY, peer)

    # remember who asked so the fake can answer
    original = console.datagram_received

    def spy(data: bytes, addr: tuple[str, int]) -> None:
        console.last_peer = addr
        original(data, addr)
        asyncio.get_running_loop().create_task(reply_noise_then_real())

    console.datagram_received = spy  # type: ignore[method-assign]
    try:
        status = await ddp.async_search("127.0.0.1", port=port, timeout=1)
    finally:
        transport.close()
    assert status.state is HostState.STANDBY


async def test_wake_and_wait_resends_wakeup_until_on() -> None:
    console, port, transport = await _start(RESP_STANDBY)
    loop = asyncio.get_running_loop()
    loop.call_later(0.5, lambda: setattr(console, "response", RESP_ON))
    try:
        status = await ddp.async_wake_and_wait(
            "127.0.0.1",
            "30303030303030303030303030306666",
            port=port,
            timeout=3,
            resend_interval=0.2,
            poll_interval=0.1,
        )
    finally:
        transport.close()
    assert status.state is HostState.ON
    wakeups = [d for d in console.received if d.startswith(b"WAKEUP")]
    assert len(wakeups) >= 2
