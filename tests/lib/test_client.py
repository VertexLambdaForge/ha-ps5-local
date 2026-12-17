"""Ps5Client policy tests: idempotency, locking and error paths (no sockets)."""

from __future__ import annotations

import asyncio

import pytest

from ps5local import client as client_mod
from ps5local.client import Ps5Client
from ps5local.errors import Ps5AuthError, Ps5BusyError, Ps5ConnectionError, Ps5ProtocolError
from ps5local.models import HostState, HostStatus, Registration

REG = Registration(regist_key="31323334353637383930616263646566", rp_key="ab" * 16)


def _status(state: HostState) -> HostStatus:
    return HostStatus(state=state, host_id="AABBCCDDEEFF")


class Calls:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.states = [HostState.ON]
        self.standby_error: Exception | None = None
        self.in_flight = 0
        self.max_in_flight = 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    c = Calls()

    async def search(host: str, **kw: object) -> HostStatus:
        state = c.states[0] if len(c.states) == 1 else c.states.pop(0)
        return _status(state)

    async def wake_and_wait(host: str, key: str, **kw: object) -> HostStatus:
        c.events.append("wake")
        return _status(HostState.ON)

    async def wait_for_state(host: str, wanted: HostState, **kw: object) -> HostStatus:
        c.events.append(f"wait:{wanted.value}")
        return _status(wanted)

    async def standby(host: str, reg: Registration, **kw: object) -> None:
        c.in_flight += 1
        c.max_in_flight = max(c.max_in_flight, c.in_flight)
        await asyncio.sleep(0.02)
        c.in_flight -= 1
        if c.standby_error:
            raise c.standby_error
        c.events.append("standby")

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    monkeypatch.setattr(client_mod.ddp, "async_wake_and_wait", wake_and_wait)
    monkeypatch.setattr(client_mod.ddp, "async_wait_for_state", wait_for_state)
    monkeypatch.setattr(client_mod, "async_standby", standby)
    return c


async def test_wake_is_noop_when_already_on(calls: Calls) -> None:
    status = await Ps5Client("h", REG).async_wake()
    assert status.state is HostState.ON
    assert calls.events == []


async def test_wake_sends_wakeup_from_standby(calls: Calls) -> None:
    calls.states = [HostState.STANDBY]
    await Ps5Client("h", REG).async_wake()
    assert calls.events == ["wake"]


async def test_wake_never_sends_the_key_to_a_silent_address(calls: Calls) -> None:
    calls.states = [HostState.OFF]
    status = await Ps5Client("h", REG).async_wake(timeout=0.3)
    assert status.state is HostState.OFF
    assert calls.events == []


async def test_wake_waits_for_a_silent_console_to_answer(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_mod, "_SILENT_POLL_INTERVAL", 0.01)
    calls.states = [HostState.OFF, HostState.OFF, HostState.STANDBY]
    status = await Ps5Client("h", REG, expected_host_id="aabbccddeeff").async_wake(timeout=5)
    assert status.state is HostState.ON
    assert calls.events == ["wake"]


@pytest.mark.parametrize("host_id", [None, "111111111111"])
@pytest.mark.parametrize("op", ["async_wake", "async_standby"])
async def test_wrong_or_missing_identity_gets_no_credentials(
    calls: Calls, monkeypatch: pytest.MonkeyPatch, op: str, host_id: str | None
) -> None:
    state = HostState.STANDBY if op == "async_wake" else HostState.ON

    async def search(host: str, **kw: object) -> HostStatus:
        return HostStatus(state=state, host_id=host_id)

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    with pytest.raises(Ps5ConnectionError):
        await getattr(Ps5Client("h", REG, expected_host_id="aabbccddeeff"), op)()
    assert calls.events == []


async def test_identity_check_is_case_insensitive(calls: Calls) -> None:
    calls.states = [HostState.STANDBY]
    status = await Ps5Client("h", REG, expected_host_id="aabbccddeeff").async_wake()
    assert status.state is HostState.ON
    assert calls.events == ["wake"]


async def test_garbage_first_answer_is_treated_as_silence(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_mod, "_SILENT_POLL_INTERVAL", 0.01)
    answers: list[object] = [Ps5ProtocolError("garbage"), _status(HostState.STANDBY)]

    async def search(host: str, **kw: object) -> HostStatus:
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, HostStatus)
        return answer

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    status = await Ps5Client("h", REG).async_wake(timeout=5)
    assert status.state is HostState.ON


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -1.0])
async def test_unbounded_timeouts_are_refused(calls: Calls, timeout: float) -> None:
    with pytest.raises(ValueError):
        await Ps5Client("h", REG).async_wake(timeout=timeout)
    with pytest.raises(ValueError):
        await Ps5Client("h", REG).async_standby(timeout=timeout)


@pytest.mark.parametrize("state", [HostState.STANDBY, HostState.OFF])
async def test_standby_is_noop_when_not_on(calls: Calls, state: HostState) -> None:
    calls.states = [state]
    status = await Ps5Client("h", REG).async_standby()
    assert status.state is state
    assert calls.events == []


async def test_standby_when_on_waits_for_standby(calls: Calls) -> None:
    status = await Ps5Client("h", REG).async_standby()
    assert calls.events == ["standby", "wait:standby"]
    assert status.state is HostState.STANDBY


async def test_busy_error_propagates_and_is_not_retried(calls: Calls) -> None:
    calls.standby_error = Ps5BusyError("in use")
    with pytest.raises(Ps5BusyError):
        await Ps5Client("h", REG).async_standby()
    assert calls.events == []  # no standby, no waiting


async def test_commands_never_overlap(calls: Calls) -> None:
    c = Ps5Client("h", REG)
    await asyncio.gather(c.async_standby(), c.async_standby(), c.async_standby())
    assert calls.max_in_flight == 1


async def test_unregistered_client_cannot_send_power_commands(calls: Calls) -> None:
    c = Ps5Client("h")
    with pytest.raises(Ps5AuthError):
        await c.async_wake()
    with pytest.raises(Ps5AuthError):
        await c.async_standby()
    assert (await c.async_status()).state is HostState.ON  # status needs no registration


async def test_corrupt_stored_key_on_wake_is_an_auth_error(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls.states = [HostState.STANDBY]

    async def broken(host: str, key: str, **kw: object) -> HostStatus:
        raise ValueError("registration key has an unexpected format")

    monkeypatch.setattr(client_mod.ddp, "async_wake_and_wait", broken)
    with pytest.raises(Ps5AuthError):
        await Ps5Client("h", REG).async_wake()
