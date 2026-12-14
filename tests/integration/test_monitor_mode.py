"""Read-only (monitor) mode: setup, flows, upgrade to full control, reauth, options, diagnostics."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ps5_local.const import (
    CONF_HOST_ID,
    CONF_MODE,
    CONF_REGISTRATION,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    MODE_FULL,
    MODE_MONITOR,
    entry_mode,
)
from custom_components.ps5_local.diagnostics import async_get_config_entry_diagnostics
from custom_components.ps5_local.ps5local import HostState, Registration

from .conftest import ACCOUNT_ID, HOST, HOST_ID, REGISTRATION, FakeClient, status

SEARCH = "custom_components.ps5_local.config_flow.async_search"
REGISTER = "custom_components.ps5_local.config_flow.async_register"
NEW_REGISTRATION = Registration.from_dict({**REGISTRATION, "rp_key": "cd" * 16})

PLAYER = "media_player.test_ps5"
SENSOR = "sensor.test_ps5_power_state"
BINARY = "binary_sensor.test_ps5_power"


@pytest.fixture
def monitor_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="TEST-PS5",
        unique_id=HOST_ID,
        data={CONF_HOST: HOST, CONF_HOST_ID: HOST_ID, CONF_MODE: MODE_MONITOR},
    )


@pytest.fixture
def setup_monitor(
    hass: HomeAssistant, monitor_entry: MockConfigEntry, client: FakeClient
) -> Callable[[], Any]:
    async def _setup() -> MockConfigEntry:
        monitor_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(monitor_entry.entry_id)
        await hass.async_block_till_done()
        return monitor_entry

    return _setup


async def _start_flow(hass: HomeAssistant) -> dict[str, Any]:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _to_menu(hass: HomeAssistant) -> dict[str, Any]:
    result = await _start_flow(hass)
    with patch(SEARCH, AsyncMock(return_value=status(HostState.STANDBY))):
        return await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_HOST: HOST})


# --- config flow: mode menu ------------------------------------------------------------------


async def test_mode_menu_follows_the_console_probe(hass: HomeAssistant) -> None:
    result = await _to_menu(hass)
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "mode"
    assert result["menu_options"] == ["control", "monitor"]
    assert result["description_placeholders"] == {"name": "TEST-PS5"}


async def test_monitor_flow_creates_the_entry_without_pairing(
    hass: HomeAssistant, client: FakeClient
) -> None:
    result = await _to_menu(hass)
    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "monitor"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "TEST-PS5"
    register.assert_not_awaited()
    assert result["data"] == {CONF_HOST: HOST, CONF_HOST_ID: HOST_ID, CONF_MODE: MODE_MONITOR}
    assert CONF_REGISTRATION not in result["data"]
    created = result["result"]
    assert created.unique_id == HOST_ID and created.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR) is not None and hass.states.get(BINARY) is not None
    assert not hass.states.async_entity_ids("media_player")
    assert client.registration is None


async def test_control_option_continues_with_pairing_and_stores_the_mode(
    hass: HomeAssistant, client: FakeClient
) -> None:
    result = await _to_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "control"}
    )
    assert result["step_id"] == "account_manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    with patch(REGISTER, AsyncMock(return_value=NEW_REGISTRATION)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODE] == MODE_FULL
    assert result["data"][CONF_REGISTRATION] == NEW_REGISTRATION.to_dict()
    assert hass.states.get(PLAYER) is not None


async def test_entries_without_a_mode_are_full(entry: MockConfigEntry) -> None:
    assert CONF_MODE not in entry.data  # entries created before modes existed
    assert entry_mode(entry.data) == MODE_FULL
    assert entry_mode({CONF_MODE: MODE_MONITOR}) == MODE_MONITOR
    assert entry_mode({CONF_MODE: "something-else"}) == MODE_FULL


# --- setup -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "powered", "power"),
    [
        (HostState.ON, "on", "on"),
        (HostState.STANDBY, "off", "standby"),
        (HostState.OFF, "off", "off"),
    ],
)
async def test_monitor_setup_has_only_the_read_entities(
    hass: HomeAssistant, setup_monitor, client: FakeClient, state, powered, power
) -> None:
    client.state = state
    entry = await setup_monitor()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(BINARY).state == powered
    assert hass.states.get(SENSOR).state == power
    assert not hass.states.async_entity_ids("media_player")  # nothing to turn on without pairing
    assert hass.states.get(BINARY).attributes["device_class"] == "power"
    assert client.registration is None and client.host == HOST
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)  # no reauth


async def test_monitor_entry_follows_state_changes(
    hass: HomeAssistant, setup_monitor, client: FakeClient
) -> None:
    entry = await setup_monitor()
    assert hass.states.get(BINARY).state == "on"
    client.state = HostState.STANDBY
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(BINARY).state == "off" and hass.states.get(SENSOR).state == "standby"
    client.state = HostState.ON
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(BINARY).state == "on" and hass.states.get(SENSOR).state == "on"


async def test_full_setup_adds_the_binary_sensor_to_the_media_player(
    hass: HomeAssistant, setup_entry, client: FakeClient
) -> None:
    await setup_entry()
    assert hass.states.get(PLAYER).state == "on"
    assert hass.states.get(BINARY).state == "on" and hass.states.get(SENSOR).state == "on"


async def test_unique_ids_are_the_same_in_both_modes(
    hass: HomeAssistant, monitor_entry, setup_monitor, client: FakeClient
) -> None:
    await setup_monitor()
    registry = er.async_get(hass)
    assert registry.async_get(SENSOR).unique_id == f"{HOST_ID}_power_state"
    assert registry.async_get(BINARY).unique_id == f"{HOST_ID}_power"
    # The same device is shared by every entity.
    assert registry.async_get(SENSOR).device_id == registry.async_get(BINARY).device_id


async def test_full_entry_without_registration_still_asks_for_reauth(
    hass: HomeAssistant, client: FakeClient
) -> None:
    broken = MockConfigEntry(
        domain=DOMAIN,
        title="TEST-PS5",
        unique_id=HOST_ID,
        data={CONF_HOST: HOST, CONF_HOST_ID: HOST_ID, CONF_MODE: MODE_FULL},
    )
    broken.add_to_hass(hass)
    await hass.config_entries.async_setup(broken.entry_id)
    await hass.async_block_till_done()
    assert broken.state is ConfigEntryState.SETUP_ERROR
    assert any(
        f["context"]["source"] == "reauth" and f["context"]["entry_id"] == broken.entry_id
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )


async def test_monitor_entry_reloads_cleanly(
    hass: HomeAssistant, setup_monitor, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup_monitor()
    with caplog.at_level(logging.WARNING):
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert not [r for r in caplog.records if "Ignored unload request" in r.getMessage()]
    assert not hass.states.async_entity_ids("media_player")


# --- reauth ----------------------------------------------------------------------------------


async def test_reauth_does_not_apply_to_monitor_entries(hass: HomeAssistant, setup_monitor) -> None:
    entry = await setup_monitor()
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_not_needed"
    assert CONF_REGISTRATION not in entry.data


# --- reconfigure: address and upgrade --------------------------------------------------------


async def test_reconfigure_of_a_monitor_entry_offers_a_menu(
    hass: HomeAssistant, setup_monitor
) -> None:
    entry = await setup_monitor()
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "reconfigure_menu"
    assert result["menu_options"] == ["reconfigure_address", "reconfigure_pair"]


async def test_reconfigure_of_a_full_entry_goes_straight_to_the_address(
    hass: HomeAssistant, setup_entry
) -> None:
    entry = await setup_entry()
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure_address"


async def test_monitor_entry_can_change_its_address(hass: HomeAssistant, setup_monitor) -> None:
    entry = await setup_monitor()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_address"}
    )
    assert result["step_id"] == "reconfigure_address"
    with patch(SEARCH, AsyncMock(return_value=status())):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.60"}
        )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "192.0.2.60" and entry.data[CONF_MODE] == MODE_MONITOR
    assert CONF_REGISTRATION not in entry.data


async def test_upgrade_to_full_control_pairs_and_adds_the_media_player(
    hass: HomeAssistant, setup_monitor, client: FakeClient
) -> None:
    entry = await setup_monitor()
    registry = er.async_get(hass)
    before = {
        e.entity_id: e.id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert not hass.states.async_entity_ids("media_player")

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_pair"}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure_pair"
    with patch(SEARCH, AsyncMock(return_value=status(HostState.STANDBY))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "account_manual"  # no PSN integration -> ask the user
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    assert result["step_id"] == "pair"
    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "1234 5678"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT and result["reason"] == "paired"
    register.assert_awaited_once_with(HOST, "12345678", ACCOUNT_ID)
    assert entry.data[CONF_MODE] == MODE_FULL
    assert entry.data[CONF_REGISTRATION] == NEW_REGISTRATION.to_dict()
    assert entry.data[CONF_HOST] == HOST and entry.data[CONF_HOST_ID] == HOST_ID
    assert ACCOUNT_ID not in str(dict(entry.data)) and "pin" not in entry.data
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    assert entry.state is ConfigEntryState.LOADED  # reloaded
    assert client.registration == NEW_REGISTRATION  # the client now gets the pairing
    assert hass.states.get(PLAYER).state == "on"
    after = {e.entity_id: e.id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert set(after) == {PLAYER, SENSOR, BINARY}
    assert all(after[entity_id] == before[entity_id] for entity_id in before)  # none replaced


async def test_upgrade_shows_the_error_when_the_console_does_not_answer(
    hass: HomeAssistant, setup_monitor
) -> None:
    entry = await setup_monitor()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_pair"}
    )
    with patch(SEARCH, AsyncMock(return_value=status(HostState.OFF))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reconfigure_pair" and result["errors"] == {
        "base": "cannot_connect"
    }


async def test_upgrade_aborts_if_the_address_is_another_console(
    hass: HomeAssistant, setup_monitor
) -> None:
    entry = await setup_monitor()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_pair"}
    )
    with patch(SEARCH, AsyncMock(return_value=status(host_id="112233445566"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_device"
    assert entry.data[CONF_MODE] == MODE_MONITOR


# --- options and diagnostics -----------------------------------------------------------------


async def _change_interval(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert entry.runtime_data.update_interval.total_seconds() == 5
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 12}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SCAN_INTERVAL] == 12
    assert entry.runtime_data.update_interval.total_seconds() == 12  # reloaded


async def test_monitor_options_change_the_polling_interval(
    hass: HomeAssistant, setup_monitor
) -> None:
    entry = await setup_monitor()
    await _change_interval(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.states.async_entity_ids("media_player")


async def test_full_options_change_the_polling_interval(hass: HomeAssistant, setup_entry) -> None:
    entry = await setup_entry()
    await _change_interval(hass, entry)
    assert hass.states.get(PLAYER) is not None


async def test_diagnostics_report_the_mode_of_a_monitor_entry(
    hass: HomeAssistant, setup_monitor
) -> None:
    entry = await setup_monitor()
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["entry"]["mode"] == MODE_MONITOR
    assert diagnostics["entry"]["data"][CONF_MODE] == MODE_MONITOR
    dump = json.dumps(diagnostics)
    for private in (HOST, HOST_ID, "TEST-PS5"):
        assert private not in dump, f"{private!r} leaked into diagnostics"
    assert '"state": "on"' in dump


async def test_diagnostics_report_full_for_entries_without_a_mode(
    hass: HomeAssistant, setup_entry
) -> None:
    entry = await setup_entry()
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["entry"]["mode"] == MODE_FULL
    assert diagnostics["entry"]["data"][CONF_REGISTRATION] == "**REDACTED**"
    assert REGISTRATION["rp_key"] not in json.dumps(diagnostics)


async def _live_entities_after_unload(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    registry = er.async_get(hass)
    entity_ids = [e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)]
    assert entity_ids, "the entry registered no entities"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    return [e for e in entity_ids if hass.states.get(e).state != "unavailable"]


async def test_unload_takes_down_every_entity_in_monitor_mode(hass, setup_monitor) -> None:
    entry = await setup_monitor()
    assert await _live_entities_after_unload(hass, entry) == []


async def test_unload_takes_down_every_entity_in_full_mode(hass, setup_entry) -> None:
    """Includes the media_player: unloading only the monitor platforms would leave it alive."""
    entry = await setup_entry()
    assert hass.states.get("media_player.test_ps5") is not None
    assert await _live_entities_after_unload(hass, entry) == []
