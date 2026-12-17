"""Silence while the console changes power state must not flap the entities to `off`."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant

from custom_components.ps5_local.const import OFF_GRACE_SECONDS
from custom_components.ps5_local.ps5local import HostState

SENSOR = "sensor.test_ps5_power_state"
PLAYER = "media_player.test_ps5"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


async def _setup(hass, setup_entry, client, clock, state):
    client.state = state
    entry = await setup_entry()
    entry.runtime_data._now = clock
    return entry.runtime_data


async def _poll(hass: HomeAssistant, coordinator, client, state: HostState, advance: float = 5):
    client.state = state
    coordinator._now.t += advance  # type: ignore[attr-defined]
    await coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_silence_after_rest_mode_does_not_flap(hass, setup_entry, client, clock) -> None:
    """The measured sequence after a turn_off: standby, silence, standby, silence, standby."""
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.STANDBY)
    seen = [hass.states.get(SENSOR).state]
    for state in (
        HostState.OFF,
        HostState.STANDBY,
        HostState.OFF,
        HostState.OFF,
        HostState.STANDBY,
    ):
        await _poll(hass, coordinator, client, state, advance=10)
        seen.append(hass.states.get(SENSOR).state)
    assert set(seen) == {"standby"}, seen


async def test_wake_silence_keeps_standby_until_the_console_answers(
    hass, setup_entry, client, clock
) -> None:
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.STANDBY)
    for _ in range(2):
        await _poll(hass, coordinator, client, HostState.OFF, advance=5)
        assert hass.states.get(SENSOR).state == "standby"
    await _poll(hass, coordinator, client, HostState.ON, advance=5)
    assert hass.states.get(SENSOR).state == "on"  # a real answer is reported at once
    assert hass.states.get(PLAYER).state == "on"


async def test_a_console_that_stays_silent_becomes_off_after_the_grace_window(
    hass, setup_entry, client, clock
) -> None:
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.ON)
    await _poll(hass, coordinator, client, HostState.OFF, advance=5)  # silence starts
    await _poll(hass, coordinator, client, HostState.OFF, advance=OFF_GRACE_SECONDS - 10)
    assert hass.states.get(SENSOR).state == "on"  # 5 s short of the window
    await _poll(hass, coordinator, client, HostState.OFF, advance=10)
    assert hass.states.get(SENSOR).state == "off"
    assert hass.states.get(PLAYER).state == "off"


async def test_an_answer_restarts_the_silence_timer(hass, setup_entry, client, clock) -> None:
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.STANDBY)
    await _poll(hass, coordinator, client, HostState.OFF, advance=5)
    await _poll(hass, coordinator, client, HostState.OFF, advance=OFF_GRACE_SECONDS - 10)
    await _poll(hass, coordinator, client, HostState.STANDBY, advance=5)  # it answered
    await _poll(hass, coordinator, client, HostState.OFF, advance=5)  # new silence
    await _poll(hass, coordinator, client, HostState.OFF, advance=OFF_GRACE_SECONDS - 10)
    assert hass.states.get(SENSOR).state == "standby"  # not 2 x 50 s in a row


async def test_a_console_that_never_answered_is_off_at_once(
    hass, setup_entry, client, clock
) -> None:
    """After a Home Assistant restart with the console unplugged there is no state to hold."""
    await _setup(hass, setup_entry, client, clock, HostState.OFF)
    assert hass.states.get(SENSOR).state == "off"


async def test_a_command_result_is_not_masked_by_the_silence_that_follows(
    hass, setup_entry, client, clock
) -> None:
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.ON)
    await hass.services.async_call("media_player", "turn_off", {"entity_id": PLAYER}, blocking=True)
    assert hass.states.get(SENSOR).state == "standby"
    for _ in range(3):
        await _poll(hass, coordinator, client, HostState.OFF, advance=10)  # post-rest silence
        assert hass.states.get(SENSOR).state == "standby"
        assert hass.states.get(PLAYER).state == "off"


async def test_turn_off_during_silence_keeps_the_grace(hass, setup_entry, client, clock) -> None:
    """The console went to rest with its controller and is silent; the player still shows on.

    Turning it off then finds nothing to do (``OFF``). That must not report ``off`` at once:
    an automation that cuts the power on ``off`` would fire with the console resting.
    """
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.ON)
    await _poll(hass, coordinator, client, HostState.OFF, advance=10)  # silent, grace holds "on"
    assert hass.states.get(SENSOR).state == "on"
    await hass.services.async_call("media_player", "turn_off", {"entity_id": PLAYER}, blocking=True)
    assert hass.states.get(SENSOR).state == "on"  # still within the grace window
    await _poll(hass, coordinator, client, HostState.STANDBY, advance=10)
    assert hass.states.get(SENSOR).state == "standby"


async def test_a_command_answer_restarts_the_silence_timer(
    hass, setup_entry, client, clock
) -> None:
    coordinator = await _setup(hass, setup_entry, client, clock, HostState.STANDBY)
    await _poll(hass, coordinator, client, HostState.OFF, advance=0)  # silence starts at t0
    clock.t += OFF_GRACE_SECONDS - 10
    client.state = HostState.STANDBY
    await hass.services.async_call("media_player", "turn_on", {"entity_id": PLAYER}, blocking=True)
    assert hass.states.get(SENSOR).state == "on"
    await _poll(hass, coordinator, client, HostState.OFF, advance=20)  # t0 + grace + 10
    assert hass.states.get(SENSOR).state == "on"  # the answer to the command reset the timer


async def test_grace_window_is_not_shorter_than_the_measured_gap() -> None:
    assert OFF_GRACE_SECONDS >= 45  # measured silences after entering rest mode: up to ~40 s
