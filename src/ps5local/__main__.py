"""Test CLI: ``python -m ps5local status|register|wake|standby <host>``, ``scan <cidr>``
or ``discover`` (DDP broadcast in your own network segment).

Secrets are never taken from argv (they would leak into shell history and ``ps``);
the registration (a secret) is read from the ``PS5_REGISTRATION`` environment variable.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys

from .ddp import async_search, async_wait_for_state, async_wake
from .errors import Ps5Error
from .models import HostState, Registration
from .register import async_register
from .scan import (
    DEFAULT_BROADCAST_TIMEOUT,
    DEFAULT_SCAN_RATE,
    DEFAULT_SCAN_TIMEOUT,
    async_discover_broadcast,
    async_scan_subnet,
)
from .session import async_standby


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ps5local")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="query the console state over DDP")
    status.add_argument("host")

    wake = sub.add_parser("wake", help="wake the console (needs PS5_REGISTRATION in the env)")
    wake.add_argument("host")
    wake.add_argument("--timeout", type=float, default=30.0)

    standby = sub.add_parser("standby", help="put the console in standby (PS5_REGISTRATION)")
    standby.add_argument("host")
    standby.add_argument("--timeout", type=float, default=30.0)

    scan = sub.add_parser(
        "scan",
        help="find consoles in a private IPv4 range (max /22): one DDP packet per address",
    )
    scan.add_argument("cidr", help="for example 192.0.2.0/24; only scan your own network")
    scan.add_argument("--timeout", type=float, default=DEFAULT_SCAN_TIMEOUT)
    scan.add_argument("--rate", type=float, default=DEFAULT_SCAN_RATE, help="packets per second")

    discover = sub.add_parser(
        "discover",
        help="find consoles in your own network segment with a DDP broadcast",
        description=(
            "Sends one DDP SRCH broadcast per given address (default: the limited broadcast "
            "255.255.255.255) and lists the consoles that answer. A broadcast does not cross "
            "VLANs or routers; use `scan` for another network."
        ),
    )
    discover.add_argument(
        "broadcast",
        nargs="*",
        default=["255.255.255.255"],
        help="broadcast addresses, for example 192.0.2.255 (one per interface)",
    )
    discover.add_argument("--timeout", type=float, default=DEFAULT_BROADCAST_TIMEOUT)

    register = sub.add_parser(
        "register",
        help="pair with the console; prints the registration JSON to stdout (a secret!)",
    )
    register.add_argument("host")
    return parser


def _load_registration() -> Registration | None:
    raw = os.environ.get("PS5_REGISTRATION", "")
    if not raw:
        print("error: set PS5_REGISTRATION (the JSON printed by `register`)", file=sys.stderr)
        return None
    try:
        return Registration.from_dict(json.loads(raw))
    except (ValueError, KeyError):
        print("error: PS5_REGISTRATION is not valid", file=sys.stderr)
        return None


async def _status(host: str) -> int:
    status = await async_search(host)
    print(f"state:        {status.state.value}")
    for label, value in (
        ("host-type", status.host_type),
        ("host-name", status.host_name),
        ("system-ver", status.system_version),
        ("ddp-version", status.protocol_version),
        ("running-app", status.running_app_name or status.running_app_titleid),
    ):
        if value:
            print(f"{label + ':':13} {value}")
    return 0 if status.state is not HostState.OFF else 1


async def _scan(cidr: str, timeout: float, rate: float) -> int:
    consoles = await async_scan_subnet(cidr, timeout=timeout, rate=rate)
    for console in consoles:
        status = console.status
        print(
            f"{console.address:15} {status.state.value:8} {status.host_name or '-'} "
            f"(id {console.host_id}, system {status.system_version or '?'})"
        )
    print(f"{len(consoles)} console(s) found in {cidr}", file=sys.stderr)
    return 0 if consoles else 1


async def _discover(addresses: list[str], timeout: float) -> int:
    consoles = await async_discover_broadcast(addresses, timeout=timeout)
    for console in consoles:
        status = console.status
        print(
            f"{console.address:15} {status.state.value:8} {status.host_name or '-'} "
            f"(id {console.host_id}, system {status.system_version or '?'})"
        )
    print(f"{len(consoles)} console(s) found by broadcast", file=sys.stderr)
    return 0 if consoles else 1


async def _wake(host: str, timeout: float) -> int:
    registration = _load_registration()
    if registration is None:
        return 2
    await async_wake(host, registration.regist_key)
    return await _wait(host, HostState.ON, timeout)


async def _standby(host: str, timeout: float) -> int:
    registration = _load_registration()
    if registration is None:
        return 2
    await async_standby(host, registration)
    return await _wait(host, HostState.STANDBY, timeout)


async def _wait(host: str, wanted: HostState, timeout: float) -> int:
    loop = asyncio.get_running_loop()
    start = loop.time()
    status = await async_wait_for_state(host, wanted, timeout=timeout)
    elapsed = loop.time() - start
    if status.state is wanted:
        print(f"{wanted.value} after {elapsed:.1f} s")
        return 0
    print(f"still {status.state.value} after {elapsed:.1f} s", file=sys.stderr)
    return 1


async def _register(host: str) -> int:
    # Secrets come from env/prompt, never argv. PS5_PIN is optional; otherwise prompt.
    pin = os.environ.get("PS5_PIN") or getpass.getpass("PIN (8 digits): ")
    account_id = os.environ.get("PS5_ACCOUNT_ID", "")
    if not account_id:
        print("error: set PS5_ACCOUNT_ID", file=sys.stderr)
        return 2
    registration = await async_register(host, pin.strip(), account_id)
    print(json.dumps(registration.to_dict()))
    print(f"registered with {registration.nickname or host}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "status":
            return asyncio.run(_status(args.host))
        if args.command == "scan":
            return asyncio.run(_scan(args.cidr, args.timeout, args.rate))
        if args.command == "discover":
            return asyncio.run(_discover(args.broadcast, args.timeout))
        if args.command == "register":
            return asyncio.run(_register(args.host))
        if args.command == "standby":
            return asyncio.run(_standby(args.host, args.timeout))
        return asyncio.run(_wake(args.host, args.timeout))
    except Ps5Error as err:
        print(f"error: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
