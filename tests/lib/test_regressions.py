"""Regression tests from the 2026-12-16 review: identity, deadlines, hostile input, the CLI.

Loopback and fake data only. Several tests pin behaviour that the fake console in
``test_session.py`` cannot see because it shares the client's own crypto code.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import struct
from typing import Any

import pytest

from ps5local import _http, ddp, register, scan, session
from ps5local import client as client_mod
from ps5local.__main__ import main
from ps5local.client import Ps5Client
from ps5local.crypto import SessionCrypto
from ps5local.errors import (
    Ps5AuthError,
    Ps5ConnectionError,
    Ps5ProtocolError,
    Ps5RegistrationError,
)
from ps5local.models import HostState, HostStatus, Registration

REG = Registration(regist_key="3132333435363738", rp_key="ab" * 16)
IP = "192.0.2.10"


# --- client ---------------------------------------------------------------------------------


async def test_wakes_never_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"in": 0, "max": 0}

    async def search(host: str, **kw: object) -> HostStatus:
        return HostStatus(state=HostState.STANDBY)

    async def wake(*a: object, **kw: object) -> HostStatus:
        state["in"] += 1
        state["max"] = max(state["max"], state["in"])
        await asyncio.sleep(0.02)
        state["in"] -= 1
        return HostStatus(state=HostState.ON)

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    monkeypatch.setattr(client_mod.ddp, "async_wake_and_wait", wake)
    c = Ps5Client(IP, REG)
    await asyncio.gather(c.async_wake(), c.async_wake())
    assert state["max"] == 1


async def test_client_uses_its_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    async def search(host: str, *, port: int, **kw: object) -> HostStatus:
        seen.setdefault("search", port)
        return HostStatus(state=HostState.ON)

    async def standby(host: str, reg: Registration, *, port: int, **kw: object) -> None:
        seen["rp"] = port

    async def wait(host: str, wanted: HostState, *, port: int, **kw: object) -> HostStatus:
        seen["wait"] = port
        return HostStatus(state=wanted)

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    monkeypatch.setattr(client_mod.ddp, "async_wait_for_state", wait)
    monkeypatch.setattr(client_mod, "async_standby", standby)
    await Ps5Client(IP, REG, ddp_port=1111, rp_port=2222).async_standby()
    assert seen == {"search": 1111, "rp": 2222, "wait": 1111}


async def test_wake_uses_the_ddp_port(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, int] = {}

    async def search(host: str, *, port: int, **kw: object) -> HostStatus:
        return HostStatus(state=HostState.STANDBY)

    async def wake(host: str, key: str, *, port: int, **kw: object) -> HostStatus:
        seen["wake"] = port
        return HostStatus(state=HostState.ON)

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    monkeypatch.setattr(client_mod.ddp, "async_wake_and_wait", wake)
    await Ps5Client(IP, REG, ddp_port=1111).async_wake()
    assert seen == {"wake": 1111}


async def test_wake_budget_includes_the_first_query() -> None:
    port = _closed_udp_port()
    loop = asyncio.get_running_loop()
    start = loop.time()
    status = await Ps5Client("127.0.0.1", REG, ddp_port=port).async_wake(timeout=0.5)
    assert status.state is HostState.OFF
    assert loop.time() - start < 1.5  # was timeout + a 2 s query + the last query


# --- waiting loops --------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["wait", "wake"])
@pytest.mark.parametrize("error", [Ps5ProtocolError("garbage"), Ps5ConnectionError("unreachable")])
async def test_polling_survives_a_transient_error(
    monkeypatch: pytest.MonkeyPatch, which: str, error: Exception
) -> None:
    replies: list[object] = [error, HostStatus(state=HostState.ON)]

    async def search(host: str, **kw: object) -> HostStatus:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        assert isinstance(reply, HostStatus)
        return reply

    async def wake(*a: object, **kw: object) -> None:
        return None

    monkeypatch.setattr(ddp, "async_search", search)
    monkeypatch.setattr(ddp, "async_wake", wake)
    if which == "wait":
        s = await ddp.async_wait_for_state(IP, HostState.ON, timeout=2, interval=0.01)
    else:
        s = await ddp.async_wake_and_wait(IP, "3132", timeout=2, poll_interval=0.01)
    assert s.state is HostState.ON


async def test_wake_loop_survives_a_failed_send(monkeypatch: pytest.MonkeyPatch) -> None:
    sends = {"n": 0}

    async def wake(*a: object, **kw: object) -> None:
        sends["n"] += 1
        if sends["n"] == 1:
            raise Ps5ConnectionError("cannot open the UDP socket")

    async def search(host: str, **kw: object) -> HostStatus:
        return HostStatus(state=HostState.ON if sends["n"] >= 2 else HostState.STANDBY)

    monkeypatch.setattr(ddp, "async_search", search)
    monkeypatch.setattr(ddp, "async_wake", wake)
    s = await ddp.async_wake_and_wait(
        IP, "3132", timeout=2, resend_interval=0.01, poll_interval=0.01
    )
    assert s.state is HostState.ON


def _closed_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port: int = s.getsockname()[1]
    s.close()
    return port  # nothing listens: ICMP right away, so every query is OFF at once


@pytest.mark.parametrize("which", ["wait", "wake"])
async def test_polling_gives_up_at_the_deadline(which: str) -> None:
    port = _closed_udp_port()
    coro: Any
    if which == "wait":
        coro = ddp.async_wait_for_state(
            "127.0.0.1", HostState.ON, port=port, timeout=0.3, interval=0.05
        )
    else:
        coro = ddp.async_wake_and_wait(
            "127.0.0.1",
            "3132333435363738",
            port=port,
            timeout=0.3,
            resend_interval=0.1,
            poll_interval=0.05,
        )
    status = await asyncio.wait_for(coro, 3)
    assert status.state is HostState.OFF


async def test_silent_console_deadline_is_kept() -> None:
    """A console that never answers: each query is cut to the time left."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))  # bound but never answers: every query runs to its timeout
    try:
        loop = asyncio.get_running_loop()
        start = loop.time()
        await ddp.async_wait_for_state(
            "127.0.0.1", HostState.ON, port=sock.getsockname()[1], timeout=0.5, interval=0.1
        )
        assert loop.time() - start < 1.2
    finally:
        sock.close()


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -1.0])
async def test_endless_timeouts_are_refused(timeout: float) -> None:
    with pytest.raises(ValueError):
        await ddp.async_wait_for_state("127.0.0.1", HostState.ON, timeout=timeout)
    with pytest.raises(ValueError):
        await ddp.async_wake_and_wait("127.0.0.1", "3132", timeout=timeout)


# --- addresses ------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["localhost", "ps5.lan", "::1", "0:0:0:0:0:0:0:1", "192.0.2.010"])
async def test_non_ipv4_hosts_are_an_error_not_a_silent_off(host: str) -> None:
    with pytest.raises(Ps5ConnectionError, match="IPv4"):
        await ddp.async_search(host)
    with pytest.raises(Ps5ConnectionError, match="IPv4"):
        await ddp.async_wake(host, "3132")
    with pytest.raises(Ps5ConnectionError, match="IPv4"):
        await session.async_standby(host, REG)
    with pytest.raises(Ps5ConnectionError, match="IPv4"):
        await register.async_register(host, "12345678", 66)


# --- DDP parsing ----------------------------------------------------------------------------


def test_host_id_has_one_spelling() -> None:
    status = ddp.parse_response(b"HTTP/1.1 200 Ok\nhost-id:aabbccddeeff\n")
    assert status.host_id == "AABBCCDDEEFF"


def test_oversized_datagram_is_dropped_before_parsing() -> None:
    data = b"HTTP/1.1 200 Ok\nhost-name:" + b"A" * ddp.MAX_DATAGRAM_BYTES + b"\n"
    with pytest.raises(Ps5ProtocolError, match="too large"):
        ddp.parse_response(data)


def test_credential_strips_zero_padding() -> None:
    assert ddp.format_credential("3132330000") == str(int("123", 16))


@pytest.mark.parametrize("inner", [b"+1", b" 1", b"0x_1"])
def test_credential_needs_plain_hex_inside(inner: bytes) -> None:
    with pytest.raises(ValueError):
        ddp.format_credential(inner.hex())


def test_clean_text_drops_line_and_paragraph_separators() -> None:
    assert ddp.clean_text(" a\u2028b\u2029c ") == "abc"


def test_clean_text_keeps_joiners_but_not_bidi_overrides() -> None:
    persian = "\u062e\u0627\u0646\u0647\u200c\u06cc"
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    assert ddp.clean_text(persian) == persian
    assert ddp.clean_text(family) == family
    assert ddp.clean_text("PS5\u202eevil\u2066") == "PS5evil"


def test_parse_limits() -> None:
    assert (
        ddp.parse_response(b"HTTP/1.1 200 Ok\nhost-request-port:65535\n").host_request_port == 65535
    )
    name = "N" * 200
    status = ddp.parse_response(f"HTTP/1.1 200 Ok\nrunning-app-name:{name}\n".encode())
    assert status.running_app_name == "N" * 128


@pytest.mark.parametrize("cls", ["_Collector", "_BroadcastCollector"])
def test_result_cap_is_exactly_max_results(cls: str) -> None:
    addrs = [f"127.0.0.{i}" for i in range(1, 60)]
    col: Any = (
        scan._Collector(frozenset(addrs)) if cls == "_Collector" else scan._BroadcastCollector()
    )
    for i, a in enumerate(addrs):
        col.datagram_received(
            f"HTTP/1.1 200 Ok\nhost-type:PS5\nhost-id:{i + 1:012X}\n".encode(), (a, 9302)
        )
    assert len(col.found) == scan.MAX_RESULTS


# --- HTTP -----------------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _server(payload: bytes) -> Any:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        if payload:
            writer.write(payload)
            await writer.drain()
        await reader.read()
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield srv.sockets[0].getsockname()[1]
    finally:
        srv.close()


async def test_head_between_16k_and_64k_is_rejected() -> None:
    payload = b"HTTP/1.1 200 OK\r\nX: " + b"a" * (20 * 1024) + b"\r\n\r\n"
    async with _server(payload) as port:
        with pytest.raises(Ps5ProtocolError, match="head too large"):
            await _http.http_request("127.0.0.1", "/x", port=port, timeout=2)


async def test_complete_body_over_the_limit_is_rejected() -> None:
    n = 70 * 1024
    payload = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % n + b"x" * n
    async with _server(payload) as port:
        with pytest.raises(Ps5ProtocolError, match="too large"):
            await _http.http_request("127.0.0.1", "/x", port=port, timeout=2)


def test_reason_code_needs_exactly_eight_hex_digits() -> None:
    assert _http.reason_code({"rp-application-reason": "80108b26ff"}) == "invalid"


class _SpyWriter:
    def __init__(self, real: asyncio.StreamWriter) -> None:
        self.real, self.closed = real, False

    def write(self, data: bytes) -> None:
        self.real.write(data)

    async def drain(self) -> None:
        await self.real.drain()

    def close(self) -> None:
        self.closed = True
        self.real.close()


@pytest.mark.parametrize("cancel", [False, True])
async def test_socket_is_closed_explicitly(monkeypatch: pytest.MonkeyPatch, cancel: bool) -> None:
    spies: list[_SpyWriter] = []
    real_open = asyncio.open_connection

    async def spy_open(host: str, port: int) -> tuple[asyncio.StreamReader, _SpyWriter]:
        r, w = await real_open(host, port)
        spies.append(_SpyWriter(w))
        return r, spies[-1]

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        if not cancel:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
        await reader.read()
        writer.close()

    monkeypatch.setattr(_http.asyncio, "open_connection", spy_open)
    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        task = asyncio.create_task(_http.http_request("127.0.0.1", "/x", port=port, timeout=2))
        if cancel:
            await asyncio.sleep(0.2)
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    finally:
        srv.close()
    assert spies and spies[0].closed


# --- session --------------------------------------------------------------------------------


class _Writer:
    closed = False

    def close(self) -> None:
        self.closed = True


def _resp(status: int = 200, headers: dict[str, str] | None = None) -> _http.HttpResponse:
    return _http.HttpResponse(status, "OK", headers or {}, b"", Any, _Writer())  # type: ignore[arg-type]


def _nonce_headers() -> dict[str, str]:
    return {"rp-nonce": base64.b64encode(bytes(16)).decode()}


@pytest.mark.parametrize("nonce", [None, "!!!", "AAAAAAAAAAA="])  # missing, not base64, 8 bytes
async def test_bad_init_nonce_is_a_protocol_error(
    monkeypatch: pytest.MonkeyPatch, nonce: str | None
) -> None:
    async def fake(host: str, path: str, **kw: object) -> _http.HttpResponse:
        return _resp(headers={} if nonce is None else {"rp-nonce": nonce})

    monkeypatch.setattr(_http, "http_request", fake)
    with pytest.raises(Ps5ProtocolError):
        await session.async_standby(IP, REG, port=1, timeout=1)


async def test_control_without_server_type_is_a_protocol_error_and_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctrl = _resp()

    async def fake(host: str, path: str, **kw: object) -> _http.HttpResponse:
        return _resp(headers=_nonce_headers()) if path == session.INIT_PATH else ctrl

    monkeypatch.setattr(_http, "http_request", fake)
    with pytest.raises(Ps5ProtocolError):
        await session.async_standby(IP, REG, port=1, timeout=1)
    assert ctrl.writer.closed  # type: ignore[attr-defined]


@pytest.mark.parametrize(("refusals", "ok"), [(5, True), (6, False)])
async def test_control_connect_retry_budget(
    monkeypatch: pytest.MonkeyPatch, refusals: int, ok: bool
) -> None:
    calls = {"n": 0}

    async def fake(host: str, path: str, **kw: object) -> _http.HttpResponse:
        if path == session.INIT_PATH:
            return _resp(headers=_nonce_headers())
        calls["n"] += 1
        if calls["n"] <= refusals:
            raise _http.ConnectRefusedError("refused")
        return _resp(headers={"rp-server-type": "x"})

    monkeypatch.setattr(_http, "http_request", fake)
    monkeypatch.setattr(session, "_CTRL_CONNECT_DELAY", 0)
    if ok:
        await session._open_control(IP, REG, 1, 1)
    else:
        with pytest.raises(_http.ConnectRefusedError):
            await session._open_control(IP, REG, 1, 1)


async def test_control_timeout_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    async def fake(host: str, path: str, **kw: object) -> _http.HttpResponse:
        if path == session.INIT_PATH:
            return _resp(headers=_nonce_headers())
        calls["n"] += 1
        raise Ps5ConnectionError("timeout talking to the console")

    monkeypatch.setattr(_http, "http_request", fake)
    with pytest.raises(Ps5ConnectionError):
        await session._open_control(IP, REG, 1, 1)
    assert calls["n"] == 1  # the session nonce is single use: never sent twice


async def test_regist_key_longer_than_16_bytes_is_refused() -> None:
    with pytest.raises(Ps5AuthError, match="malformed"):
        await session.async_standby(IP, Registration("31" * 17, "ab" * 16), port=1, timeout=1)


def test_protocol_reason_is_named() -> None:
    with pytest.raises(Ps5ProtocolError, match="RP-Version mismatch"):
        session._raise_for_status(_resp(403, {"rp-application-reason": "80108b11"}), "x")


async def test_reset_after_standby_is_not_an_error() -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        if b"/init" in head:
            writer.write(
                b"HTTP/1.1 200 OK\r\nRP-Nonce: " + base64.b64encode(bytes(16)) + b"\r\n\r\n"
            )
            await writer.drain()
            writer.close()
            return
        writer.write(b"HTTP/1.1 200 OK\r\nRP-Server-Type: x\r\n\r\n")
        await writer.drain()
        await reader.readexactly(8)
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.transport.abort()  # RST, like the console going to sleep

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        await session.async_standby(
            "127.0.0.1", REG, port=srv.sockets[0].getsockname()[1], timeout=2
        )
    finally:
        srv.close()


# Golden vectors from the implementation validated against a real console. The fake console in
# test_session.py uses the same SessionCrypto, so without these a symmetric mistake would pass.
# The second pair uses counter 1 and a nonce whose bytes 0 and 7 differ after >> 3.
@pytest.mark.parametrize(
    ("rp", "nonce", "first", "second"),
    [
        (
            "000102030405060708090a0b0c0d0e0f",
            "6465666768696a6b6c6d6e6f70717273",
            "13ce19543e728608ff0a3f83bf0a8b9b",
            "1231a8a61b61f5e23952c65e4c943f66",
        ),
        (
            "ab" * 16,
            "c8c9cacbcccdcecfd0d1d2d3d4d5d6d7",
            "3ac5df7dc949484683a5445dbed79869",
            "3be3f44ec2e9018662295b677f9b5e33",
        ),
    ],
)
def test_session_crypto_vectors(rp: str, nonce: str, first: str, second: str) -> None:
    sc = SessionCrypto(bytes.fromhex(rp), bytes.fromhex(nonce))
    assert sc.encrypt(bytes(16)).hex() == first
    assert sc.encrypt(bytes(16)).hex() == second


# --- registration ---------------------------------------------------------------------------


def test_empty_record_values_are_dropped() -> None:
    assert register.parse_record(b"PS5-Nickname:\r\nRP-Key: \r\n") == {}


async def test_redirect_is_a_registration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_probe(*a: object) -> None:
        return None

    async def fake(host: str, path: str, **kw: object) -> _http.HttpResponse:
        return _resp(302)

    monkeypatch.setattr(register, "_announce", no_probe)
    monkeypatch.setattr(_http, "http_request", fake)
    with pytest.raises(Ps5RegistrationError, match="rejected"):
        await register.async_register(IP, "12345678", 66, port=1, local_port=0)


@pytest.mark.parametrize("bad", [0, 2**64, "0", True, "AAAAAAAAAAA="])
def test_account_id_range(bad: object) -> None:
    with pytest.raises(ValueError):
        register.account_id_to_base64(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("pin", ["1234567\n", "١٢٣٤٥٦٧٨", "1234 5678", 12345678])
async def test_pin_must_be_eight_ascii_digits(pin: object) -> None:
    with pytest.raises(Ps5RegistrationError):
        await register.async_register(IP, pin, 66)  # type: ignore[arg-type]


_GOOD = {"PS5-RegistKey": "3132333435363738", "RP-Key": "ab" * 16}


@pytest.mark.parametrize(
    "regist_key",
    ["4747", "31" * 17, "2b31"],  # cannot wake ("GG", "+1") or too long for the handshake
)
def test_unusable_regist_key_is_refused_at_pairing(regist_key: str) -> None:
    with pytest.raises(Ps5ProtocolError):
        register._registration_from_fields({**_GOOD, "PS5-RegistKey": regist_key})


def test_console_text_in_the_registration_is_cleaned() -> None:
    reg = register._registration_from_fields(
        {
            **_GOOD,
            "PS5-Nickname": "\x1b]0;x\x07\u202eLiving" + "A" * 300,
            "PS5-Mac": "00:11:22:33:44:55 [x]",
        }
    )
    assert reg.nickname is not None
    assert "\x1b" not in reg.nickname and "\u202e" not in reg.nickname
    assert len(reg.nickname) <= 64
    assert reg.mac is None  # not a MAC: dropped
    good = register._registration_from_fields({**_GOOD, "PS5-Mac": "A1B2C3D4E5F6"})
    assert good.mac == "A1B2C3D4E5F6"


# --- CLI ------------------------------------------------------------------------------------


def _patch_cli(monkeypatch: pytest.MonkeyPatch, **attrs: object) -> None:
    from ps5local import __main__ as cli

    for name, value in attrs.items():
        monkeypatch.setattr(cli, name, value)


def test_cli_status_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    states = iter([HostStatus(state=HostState.ON, host_name="Living\x1bRoom"), HostStatus.off()])

    async def search(host: str) -> HostStatus:
        return next(states)

    _patch_cli(monkeypatch, async_search=search)
    assert main(["status", IP]) == 0
    assert "state:        on" in capsys.readouterr().out
    assert main(["status", IP]) == 1


def test_cli_status_rejects_a_hostname(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["status", "localhost"]) == 2
    assert "IPv4" in capsys.readouterr().err


@pytest.mark.parametrize("raw", ["", "[]", "null", "{}", '{"regist_key": "zz", "rp_key": "ab"}'])
def test_cli_bad_registration_is_a_clean_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    monkeypatch.setenv("PS5_REGISTRATION", raw)
    assert main(["wake", IP]) == 2
    assert "PS5_REGISTRATION" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["wake", "standby", "scan", "discover"])
def test_cli_refuses_endless_timeouts(command: str) -> None:
    target = {"wake": IP, "standby": IP, "scan": "192.0.2.0/24", "discover": "192.0.2.255"}
    with pytest.raises(SystemExit) as exc:
        main([command, target[command], "--timeout", "nan"])
    assert exc.value.code == 2


def test_cli_refuses_a_crawling_scan_rate() -> None:
    with pytest.raises(SystemExit):
        main(["scan", "192.0.2.0/24", "--rate", "0.001"])


@pytest.mark.parametrize(
    ("command", "final", "code"),
    [("wake", HostState.ON, 0), ("standby", HostState.STANDBY, 0), ("wake", HostState.STANDBY, 1)],
)
def test_cli_power_commands_use_the_client(
    monkeypatch: pytest.MonkeyPatch, command: str, final: HostState, code: int
) -> None:
    seen: list[tuple[str, float]] = []

    class FakeClient:
        def __init__(self, host: str, registration: Registration) -> None:
            assert host == IP and registration == REG

        async def async_wake(self, *, timeout: float) -> HostStatus:
            seen.append(("wake", timeout))
            return HostStatus(state=final)

        async def async_standby(self, *, timeout: float) -> HostStatus:
            seen.append(("standby", timeout))
            return HostStatus(state=final)

    monkeypatch.setenv("PS5_REGISTRATION", json.dumps(REG.to_dict()))
    _patch_cli(monkeypatch, Ps5Client=FakeClient)
    assert main([command, IP]) == code
    assert seen == [(command, 45.0 if command == "wake" else 30.0)]


def test_cli_register_prints_json_and_a_clean_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake_register(host: str, pin: str, account: str) -> Registration:
        assert (host, pin, account) == (IP, "12345678", "66")
        return Registration(REG.regist_key, REG.rp_key, nickname="Liv\x1b[2Jing")

    monkeypatch.setenv("PS5_PIN", "12345678")
    monkeypatch.setenv("PS5_ACCOUNT_ID", "66")
    _patch_cli(monkeypatch, async_register=fake_register)
    assert main(["register", IP]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["regist_key"] == REG.regist_key
    assert "\x1b" not in out.err


def test_cli_register_needs_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PS5_PIN", "12345678")
    monkeypatch.delenv("PS5_ACCOUNT_ID", raising=False)
    assert main(["register", IP]) == 2


def test_cli_scan_lists_consoles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake_scan(cidr: str, *, timeout: float, rate: float) -> list[scan.DiscoveredConsole]:
        status = HostStatus(state=HostState.STANDBY, host_id="AABBCCDDEEFF", host_name="X")
        return [scan.DiscoveredConsole(address=IP, status=status)]

    _patch_cli(monkeypatch, async_scan_subnet=fake_scan)
    assert main(["scan", "192.0.2.0/24"]) == 0
    assert IP in capsys.readouterr().out
