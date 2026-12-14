"""Subnet scan tests: fake consoles on loopback addresses (127.0.0.x) and mocks only."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from ps5local import ddp, scan
from ps5local.errors import Ps5Error
from ps5local.models import HostState

RESP_TEMPLATE = (
    "HTTP/1.1 200 Ok\n"
    "host-id:{host_id}\n"
    "host-type:{host_type}\n"
    "host-name:{name}\n"
    "host-request-port:997\n"
    "device-discovery-protocol-version:00030010\n"
    "system-version:13000001\n"
)


def resp(
    host_id: str, name: str = "TEST-PS5", host_type: str = "PS5", standby: bool = False
) -> bytes:
    text = RESP_TEMPLATE.format(host_id=host_id, name=name, host_type=host_type)
    if standby:
        text = text.replace("200 Ok", "620 Server Standby")
    return text.encode()


class FakeConsole(asyncio.DatagramProtocol):
    """Answers every SRCH with canned datagrams; records what it receives."""

    def __init__(self, replies: list[bytes]) -> None:
        self.replies = replies
        self.received: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.received.append(data)
        assert self.transport is not None
        for reply in self.replies:
            self.transport.sendto(reply, addr)


class Spoofer(asyncio.DatagramProtocol):
    """On a SRCH it answers through another socket, bound to an address outside the range."""

    def __init__(self, via: asyncio.DatagramTransport, reply: bytes) -> None:
        self.via, self.reply = via, reply

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.via.sendto(self.reply, addr)


async def _bind(
    protocol: asyncio.DatagramProtocol, address: str, port: int = 0
) -> asyncio.DatagramTransport:
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: protocol, local_addr=(address, port))
    return transport  # type: ignore[return-value]


@asynccontextmanager
async def network(
    consoles: dict[str, list[bytes]], spoof: tuple[str, str, bytes] | None = None
) -> AsyncIterator[tuple[int, dict[str, FakeConsole]]]:
    """Start fake consoles on loopback addresses, all on one free UDP port.

    ``spoof`` is ``(listening address, replying address, reply)``.
    """
    for _ in range(10):
        transports: list[asyncio.DatagramTransport] = []
        fakes: dict[str, FakeConsole] = {}
        try:
            port = 0
            for address, replies in consoles.items():
                fakes[address] = FakeConsole(replies)
                transport = await _bind(fakes[address], address, port)
                transports.append(transport)
                port = transport.get_extra_info("sockname")[1]
            if spoof is not None:
                listen, reply_from, reply = spoof
                via = await _bind(asyncio.DatagramProtocol(), reply_from)
                transports.append(via)
                transports.append(await _bind(Spoofer(via, reply), listen, port))
        except OSError:  # port taken on one of the addresses: try another one
            for transport in transports:
                transport.close()
            continue
        break
    else:  # pragma: no cover
        raise RuntimeError("no free UDP port")
    try:
        yield port, fakes
    finally:
        for transport in transports:
            transport.close()


async def _no_sleep(_: float) -> None:
    await asyncio.sleep(0)  # let the loop deliver datagrams, but do not wait


async def _scan(port: int, cidr: str = "127.0.0.0/29") -> list[scan.DiscoveredConsole]:
    return await scan.async_scan_subnet(cidr, port=port, timeout=0.3, sleep=_no_sleep)


# --- discovery ---------------------------------------------------------------------------------


async def test_finds_several_consoles_sorted_by_address() -> None:
    async with network(
        {
            "127.0.0.4": [resp("CC0000000003", "THIRD")],
            "127.0.0.2": [resp("AA0000000001", "FIRST")],
            "127.0.0.3": [resp("BB0000000002", "SECOND", standby=True)],
        }
    ) as (port, fakes):
        found = await _scan(port)
    assert [(c.address, c.host_id, c.host_name) for c in found] == [
        ("127.0.0.2", "AA0000000001", "FIRST"),
        ("127.0.0.3", "BB0000000002", "SECOND"),
        ("127.0.0.4", "CC0000000003", "THIRD"),
    ]
    assert found[1].status.state is HostState.STANDBY
    assert found[0].status.state is HostState.ON
    assert all(fake.received == [ddp.build_search()] for fake in fakes.values())  # one SRCH each


async def test_nothing_found_returns_empty_list() -> None:
    async with network({"127.0.0.2": []}) as (port, _):
        assert await _scan(port) == []


async def test_ignores_noise_and_non_ddp_datagrams() -> None:
    noise = [b"", b"garbage", b"\xff\xfe", b"HTTP/1.1 500 Nope\n", b"HTTP/1.1 200 Ok\n"]
    async with network(
        {
            "127.0.0.2": noise,
            "127.0.0.3": [*noise, resp("AA0000000001")],  # noise first, then a real answer
        }
    ) as (port, _):
        found = await _scan(port)
    assert [c.address for c in found] == ["127.0.0.3"]


async def test_ignores_answers_from_addresses_outside_the_range() -> None:
    async with network(
        {"127.0.0.2": [resp("AA0000000001")]},
        spoof=("127.0.0.3", "127.0.0.20", resp("EE0000000009", "SPOOF")),
    ) as (port, _):
        found = await _scan(port)  # 127.0.0.20 is not inside 127.0.0.0/29
    assert [c.host_id for c in found] == ["AA0000000001"]


async def test_ignores_non_ps5_and_answers_without_host_id() -> None:
    no_id = resp("X").replace(b"host-id:X\n", b"")
    async with network(
        {
            "127.0.0.2": [resp("AA0000000001", host_type="PS4")],
            "127.0.0.3": [resp("BB0000000002")],
            "127.0.0.4": [no_id],
        }
    ) as (port, _):
        found = await _scan(port)
    assert [c.host_id for c in found] == ["BB0000000002"]


async def test_deduplicates_by_host_id() -> None:
    async with network(  # one console reachable through two addresses
        {
            "127.0.0.2": [resp("AA0000000001"), resp("AA0000000001")],
            "127.0.0.3": [resp("AA0000000001")],
        }
    ) as (port, _):
        found = await _scan(port)
    assert len(found) == 1 and found[0].host_id == "AA0000000001"


async def test_network_and_broadcast_addresses_are_not_probed() -> None:
    async with network(
        {
            "127.0.0.0": [],  # network address of the /29
            "127.0.0.2": [resp("AA0000000001")],
            "127.0.0.7": [],  # broadcast address of the /29
        }
    ) as (port, fakes):
        await _scan(port)
    assert fakes["127.0.0.0"].received == [] and fakes["127.0.0.7"].received == []
    assert len(fakes["127.0.0.2"].received) == 1


# --- validation --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cidr",
    [
        "8.8.8.0/24",  # public
        "1.2.3.4/32",
        "10.0.0.0/8",  # too big
        "10.0.0.0/21",  # 2048 addresses
        "192.168.0.0/16",
        "0.0.0.0/0",
        "0.0.0.0/22",  # "this network"
        "224.0.0.0/24",  # multicast
        "255.255.255.255/32",
        "::1/128",  # IPv6
        "fd00::/64",
        "fe80::/10",
        "192.0.2.0/33",
        "192.0.2.0/",
        "192.0.2",
        "not a network",
        "",
    ],
)
async def test_rejects_bad_ranges(cidr: str) -> None:
    with pytest.raises(scan.Ps5ScanRangeError) as info:
        await scan.async_scan_subnet(cidr, timeout=0)
    assert isinstance(info.value, ValueError) and isinstance(info.value, Ps5Error)


@pytest.mark.parametrize(
    ("cidr", "count"),
    [
        ("10.0.0.0/22", 1022),  # the largest accepted range
        ("172.16.5.0/24", 254),
        ("192.0.2.7/24", 254),  # host bits tolerated
        ("192.168.1.5", 1),  # a single address
        ("127.0.0.0/29", 6),
        ("192.0.2.0/31", 2),
    ],
)
def test_accepts_private_ranges(cidr: str, count: int) -> None:
    network = scan.parse_scan_network(cidr)
    assert network.is_private and len(list(network.hosts())) == count


@pytest.mark.parametrize(("rate", "timeout"), [(0, 1.0), (-5, 1.0), (10, -1.0)])
async def test_rejects_bad_parameters(rate: float, timeout: float) -> None:
    with pytest.raises(scan.Ps5ScanRangeError):
        await scan.async_scan_subnet("127.0.0.0/29", rate=rate, timeout=timeout)


# --- pacing ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("rate", "count"), [(250, 1022), (250, 24), (100, 254), (7, 20), (1, 3)])
async def test_pacing_never_exceeds_the_rate(rate: int, count: int) -> None:
    """Virtual clock: sleeping advances time, sending takes none (the best case for a burst)."""
    now_ms = 0
    sent_at: list[int] = []

    async def sleep(delay: float) -> None:
        nonlocal now_ms
        now_ms += round(delay * 1000)

    await scan.send_paced(
        lambda _: sent_at.append(now_ms),
        (f"192.0.2.{i}" for i in range(count)),
        rate=rate,
        sleep=sleep,
    )

    assert len(sent_at) == count
    for start in sent_at:  # any 1 s window starting at a packet holds at most `rate` packets
        assert sum(1 for t in sent_at if start <= t < start + 1000) <= max(rate, 1)
    burst = scan.burst_size(rate)
    per_burst = [sent_at.count(t) for t in sorted(set(sent_at))]
    assert max(per_burst) <= burst
    assert all(n == burst for n in per_burst[:-1])  # full bursts, remainder last
    if count > burst:
        assert len(per_burst) > 1  # bursts really are separated in time


async def test_pacing_pauses_between_bursts_only() -> None:
    events: list[str] = []

    async def sleep(delay: float) -> None:
        events.append(f"sleep {delay:.2f}")

    await scan.send_paced(
        lambda address: events.append(address), ["a", "b", "c", "d", "e"], rate=20, sleep=sleep
    )
    # rate 20/s -> bursts of 2 every 0.1 s; no sleep before the first burst or after the last
    assert events == ["a", "b", "sleep 0.10", "c", "d", "sleep 0.10", "e"]


async def test_scan_uses_the_pacing_for_every_address() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)

    async with network({"127.0.0.2": [resp("AA0000000001")]}) as (port, fakes):
        found = await scan.async_scan_subnet(
            "127.0.0.0/24", port=port, timeout=0.3, rate=100, sleep=sleep
        )
    assert [c.host_id for c in found] == ["AA0000000001"]
    assert len(fakes["127.0.0.2"].received) == 1
    assert len(delays) == math.ceil(254 / scan.burst_size(100)) - 1  # 254 hosts in bursts of 10
    assert delays == [pytest.approx(0.1)] * len(delays)
