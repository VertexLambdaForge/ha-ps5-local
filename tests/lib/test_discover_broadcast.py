"""Broadcast search tests: fake consoles on loopback only (127.0.0.0/8), never a real network."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from ps5local import ddp, scan
from ps5local.__main__ import main
from ps5local.errors import Ps5ConnectionError, Ps5Error
from ps5local.models import DiscoveredConsole, HostState, HostStatus

from .test_scan import resp

LOOPBACK_BROADCAST = "127.255.255.255"  # the broadcast address of 127.0.0.0/8: never leaves lo


class FakeSegment(asyncio.DatagramProtocol):
    """Listens on every address of the port (as a console does) and answers each SRCH.

    The replies leave through sockets bound to other loopback addresses, so every fake
    console answers from its own IP, as real consoles do.
    """

    def __init__(
        self,
        voices: dict[str, list[bytes]],
        extra: list[tuple[str, bytes]] | None = None,
    ) -> None:
        self.voices = voices  # source address -> datagrams it sends back
        self.extra = extra or []  # (source address, datagram), sent before the voices
        self.received: list[bytes] = []
        self.out: dict[str, asyncio.DatagramTransport] = {}

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.received.append(data)
        for source, datagram in self.extra:
            self.out[source].sendto(datagram, addr)
        for source, datagrams in self.voices.items():
            for datagram in datagrams:
                self.out[source].sendto(datagram, addr)


async def _bind(protocol: asyncio.DatagramProtocol, address: str) -> asyncio.DatagramTransport:
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: protocol, local_addr=(address, 0))
    return transport  # type: ignore[return-value]


@asynccontextmanager
async def segment(
    voices: dict[str, list[bytes]], extra: list[tuple[str, bytes]] | None = None
) -> AsyncIterator[tuple[int, FakeSegment]]:
    fake = FakeSegment(voices, extra)
    sources = set(voices) | {source for source, _ in fake.extra}
    listener = await _bind(fake, "0.0.0.0")
    port = listener.get_extra_info("sockname")[1]
    transports = [listener]
    try:
        for source in sources:
            out = await _bind(asyncio.DatagramProtocol(), source)
            transports.append(out)
            fake.out[source] = out
        yield port, fake
    finally:
        for transport in transports:
            transport.close()


async def _discover(port: int, addresses: Any = (LOOPBACK_BROADCAST,)) -> list[DiscoveredConsole]:
    return await scan.async_discover_broadcast(addresses, port=port, timeout=0.3)


# --- discovery ---------------------------------------------------------------------------------


async def test_finds_several_consoles_sorted_by_address() -> None:
    async with segment(
        {
            "127.0.0.4": [resp("CC0000000003", "THIRD")],
            "127.0.0.2": [resp("AA0000000001", "FIRST")],
            "127.0.0.3": [resp("BB0000000002", "SECOND", standby=True)],
        }
    ) as (port, fake):
        found = await _discover(port)
    assert [c.address for c in found] == ["127.0.0.2", "127.0.0.3", "127.0.0.4"]
    assert [c.host_id for c in found] == ["AA0000000001", "BB0000000002", "CC0000000003"]
    assert [c.status.state for c in found] == [HostState.ON, HostState.STANDBY, HostState.ON]
    assert [c.status.host_name for c in found] == ["FIRST", "SECOND", "THIRD"]
    assert fake.received == [ddp.build_search()]  # a single, standard SRCH


async def test_answers_are_not_filtered_by_source_address() -> None:
    """Unlike the scan, any source counts: the broadcast address is never the answering one."""
    async with segment({"127.0.0.9": [resp("AA0000000001")]}) as (port, _):
        found = await _discover(port)
    assert [c.address for c in found] == ["127.0.0.9"]


async def test_nothing_answers() -> None:
    async with segment({}) as (port, _):
        assert await _discover(port) == []


async def test_noise_and_non_ps5_are_ignored() -> None:
    no_id = resp("X").replace(b"host-id:X\n", b"")
    async with segment(
        {"127.0.0.2": [resp("AA0000000001")]},
        extra=[
            ("127.0.0.3", b"\xff\xfe garbage"),
            ("127.0.0.3", b"SRCH * HTTP/1.1\n"),  # a request, not an answer
            ("127.0.0.3", b"HTTP/1.1 500 Nope\nhost-id:BAD\nhost-type:PS5\n"),
            ("127.0.0.4", resp("PS4000000001", host_type="PS4")),
            ("127.0.0.5", no_id),
            ("127.0.0.6", b"HTTP/1.1 200 Ok\nhost-id:\nhost-type:PS5\n"),
        ],
    ) as (port, _):
        found = await _discover(port)
    assert [c.host_id for c in found] == ["AA0000000001"]


async def test_duplicate_host_id_keeps_the_first_answer() -> None:
    async with segment(
        {"127.0.0.2": [resp("AA0000000001", "ONE"), resp("AA0000000001", "TWO")]},
        extra=[("127.0.0.3", resp("AA0000000001", "OTHER-INTERFACE"))],
    ) as (port, _):
        found = await _discover(port)
    assert len(found) == 1 and found[0].host_id == "AA0000000001"
    assert found[0].address == "127.0.0.3"  # its answer is sent first
    assert found[0].status.host_name == "OTHER-INTERFACE"


async def test_each_distinct_address_is_searched_once() -> None:
    """Duplicates (also in another spelling) are sent once; distinct addresses once each."""
    async with segment({"127.0.0.2": [resp("AA0000000001")]}) as (port, fake):
        found = await _discover(
            port,
            [
                LOOPBACK_BROADCAST,
                f" {LOOPBACK_BROADCAST} ",
                ipaddress.IPv4Address(LOOPBACK_BROADCAST),
                "127.0.0.1",  # a second, distinct destination on the same segment
            ],
        )
    assert len(fake.received) == 2
    assert len(found) == 1  # both searches were answered by the same console


async def test_broadcast_is_enabled_on_the_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    options: list[Any] = []
    real = socket.socket.setsockopt

    def spy(self: socket.socket, level: int, name: int, *rest: Any) -> None:
        if (level, name) == (socket.SOL_SOCKET, socket.SO_BROADCAST):
            options.append(rest[0])
        real(self, level, name, *rest)

    monkeypatch.setattr(socket.socket, "setsockopt", spy)
    async with segment({}) as (port, _):
        await _discover(port)
    assert options == [1]


async def test_waits_for_the_timeout() -> None:
    loop = asyncio.get_running_loop()
    async with segment({}) as (port, _):
        start = loop.time()
        await scan.async_discover_broadcast([LOOPBACK_BROADCAST], port=port, timeout=0.5)
        elapsed = loop.time() - start
    assert 0.45 <= elapsed < 3


async def test_socket_failure_is_a_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*args: object, **kwargs: object) -> None:
        raise OSError("no sockets for you")

    monkeypatch.setattr(asyncio.get_running_loop(), "create_datagram_endpoint", boom)
    with pytest.raises(Ps5ConnectionError) as info:
        await scan.async_discover_broadcast([LOOPBACK_BROADCAST], port=9, timeout=0)
    assert isinstance(info.value, Ps5Error)


# --- validation ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "not-an-ip",
        "",
        "192.0.2.256",
        "192.0.2.0/24",
        "::1",
        "ff02::1",
        "224.0.0.251",  # multicast
        "0.0.0.0",
        "example.com",
        None,
    ],
)
def test_invalid_addresses_are_rejected(bad: object) -> None:
    with pytest.raises(scan.Ps5BroadcastAddressError) as info:
        scan.parse_broadcast_addresses(["192.0.2.255", bad])  # type: ignore[list-item]
    assert isinstance(info.value, ValueError) and isinstance(info.value, Ps5Error)


def test_no_addresses_is_an_error() -> None:
    with pytest.raises(scan.Ps5BroadcastAddressError, match="no broadcast address"):
        scan.parse_broadcast_addresses([])


def test_valid_addresses_are_normalized_deduplicated_and_sorted() -> None:
    result = scan.parse_broadcast_addresses(
        ["192.0.2.255", " 198.51.100.255 ", ipaddress.IPv4Address("192.0.2.255"), "255.255.255.255"]
    )
    assert result == ["192.0.2.255", "198.51.100.255", "255.255.255.255"]


def test_address_limit() -> None:
    limit = scan.MAX_BROADCAST_ADDRESSES
    ok = [f"192.0.2.{i}" for i in range(limit)]
    assert len(scan.parse_broadcast_addresses(ok)) == limit
    assert len(scan.parse_broadcast_addresses(ok + ok)) == limit  # duplicates do not count
    with pytest.raises(scan.Ps5BroadcastAddressError, match="maximum"):
        scan.parse_broadcast_addresses([*ok, "192.0.2.200"])


async def test_invalid_input_sends_nothing() -> None:
    async with segment({"127.0.0.2": [resp("AA0000000001")]}) as (port, fake):
        with pytest.raises(scan.Ps5BroadcastAddressError):
            await scan.async_discover_broadcast([LOOPBACK_BROADCAST, "nope"], port=port)
        too_many = [f"127.0.{i}.255" for i in range(scan.MAX_BROADCAST_ADDRESSES + 1)]
        with pytest.raises(scan.Ps5BroadcastAddressError):
            await scan.async_discover_broadcast(too_many, port=port)
        with pytest.raises(scan.Ps5BroadcastAddressError, match="timeout"):
            await scan.async_discover_broadcast([LOOPBACK_BROADCAST], port=port, timeout=-1)
        await asyncio.sleep(0.1)
    assert fake.received == []


# --- CLI -----------------------------------------------------------------------------------------


def test_cli_discover_prints_what_the_library_returns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI is exercised with a stand-in for the search: it never touches a real network."""
    calls: list[tuple[list[str], float]] = []

    async def fake_discover(addresses: Any, *, timeout: float) -> list[DiscoveredConsole]:
        calls.append((list(addresses), timeout))
        status = HostStatus(
            state=HostState.ON, host_id="AA0000000001", host_name="TEST-PS5", host_type="PS5"
        )
        return [DiscoveredConsole(address="192.0.2.50", status=status)]

    monkeypatch.setattr("ps5local.__main__.async_discover_broadcast", fake_discover)
    assert main(["discover", "192.0.2.255", "--timeout", "1.5"]) == 0
    assert calls == [(["192.0.2.255"], 1.5)]
    captured = capsys.readouterr()
    assert "192.0.2.50" in captured.out and "TEST-PS5" in captured.out
    assert "1 console(s)" in captured.err

    assert main(["discover"]) == 0
    assert calls[-1][0] == ["255.255.255.255"]  # the default


def test_cli_discover_reports_invalid_addresses(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["discover", "nope"]) == 2  # validated before any socket is opened
    assert "error:" in capsys.readouterr().err
