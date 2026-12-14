"""Gaps found in review: range allow-list, numeric ordering, first answer wins, no leaks."""

from __future__ import annotations

import asyncio
import contextlib
import os

import pytest

from ps5local import scan

from .test_scan import _no_sleep, _scan, network, resp

# --- allow-list (a range is scanned only if it lies inside one of these) --------------------------


@pytest.mark.parametrize(
    "cidr",
    ["10.0.0.0/24", "172.16.0.0/22", "172.31.255.0/24", "192.168.1.0/24", "127.0.0.0/29"]
    + ["192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"],
)
def test_allowed_ranges(cidr: str) -> None:
    scan.parse_scan_network(cidr)


@pytest.mark.parametrize(
    "cidr",
    [
        "169.254.169.254/32",  # link-local: cloud metadata endpoints live here
        "169.254.0.0/22",
        "198.18.0.0/22",  # benchmarking
        "192.0.0.0/24",
        "100.64.0.0/22",  # carrier-grade NAT
        "172.32.0.0/24",  # just outside 172.16.0.0/12
        "11.0.0.0/24",
        "8.8.8.0/24",
        "0.0.0.0/32",
        "224.0.0.0/24",
        "255.255.255.255/32",
        "fd00::/126",  # IPv6 unique-local: private, but not IPv4
        "::ffff:192.168.1.1/128",  # IPv4-mapped IPv6 must not slip through the IPv4 rules
        "::1/128",
    ],
)
def test_ranges_outside_the_allow_list_are_refused(cidr: str) -> None:
    with pytest.raises(scan.Ps5ScanRangeError):
        scan.parse_scan_network(cidr)


# --- parameters ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rate", "timeout"),
    [(float("nan"), 1.0), (float("inf"), 1.0), (10, float("nan")), (10, float("inf")), (10, -0.1)],
)
async def test_non_finite_parameters_are_rejected_cleanly(rate: float, timeout: float) -> None:
    with pytest.raises(scan.Ps5ScanRangeError):
        await scan.async_scan_subnet("127.0.0.0/30", rate=rate, timeout=timeout)


# --- ordering and duplicates -------------------------------------------------------------------


async def test_results_are_ordered_by_address_number_not_by_text() -> None:
    consoles = {"127.0.0.9": [resp("AAAA")], "127.0.0.10": [resp("BBBB")]}
    async with network(consoles) as (port, _):
        found = await _scan(port, "127.0.0.8/29")
    assert [c.address for c in found] == ["127.0.0.9", "127.0.0.10"]  # text order is .10, .9


async def test_the_first_answer_wins_for_a_duplicate_host_id() -> None:
    consoles = {"127.0.0.2": [resp("ABCD")], "127.0.0.3": [resp("ABCD")]}
    async with network(consoles) as (port, _):
        found = await _scan(port)
    assert [c.address for c in found] == ["127.0.0.2"]


# --- no leaked sockets ---------------------------------------------------------------------------


async def _open_fds() -> int:
    for _ in range(3):  # transports close their socket on the next loop iteration
        await asyncio.sleep(0)
    return len(os.listdir("/proc/self/fd"))


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
async def test_the_socket_is_closed_after_a_scan_and_after_cancellation() -> None:
    async with network({"127.0.0.2": [resp("AAAA")]}) as (port, _):
        before = await _open_fds()
        await _scan(port)
        assert await _open_fds() == before

        slow = asyncio.create_task(
            scan.async_scan_subnet("127.0.0.0/29", port=port, timeout=30.0, sleep=_no_sleep)
        )
        await asyncio.sleep(0.2)  # sent everything, now waiting for late answers
        slow.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await slow
        assert await _open_fds() == before


async def test_a_flood_of_fake_consoles_is_capped() -> None:
    """One sender inventing hundreds of consoles must not grow the result list without limit."""
    replies = [resp(f"{n:012X}") for n in range(200)]
    async with network({"127.0.0.2": replies}) as (port, _):
        found = await _scan(port)
    assert len(found) == scan.MAX_RESULTS
