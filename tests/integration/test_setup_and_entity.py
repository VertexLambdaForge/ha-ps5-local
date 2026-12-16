"""Setup, coordinator behaviour and the media_player entity."""

from __future__ import annotations

import logging

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ps5_local.const import CONF_REGISTRATION, DOMAIN
from custom_components.ps5_local.ps5local import (
    HostState,
    Ps5AuthError,
    Ps5BusyError,
    Ps5ConnectionError,
    Ps5ProtocolError,
    Registration,
)

from .conftest import HOST, HOST_ID, REGISTRATION

ENTITY = "media_player.test_ps5"
SENSOR = "sensor.test_ps5_power_state"


async def _call(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call("media_player", service, {"entity_id": ENTITY}, blocking=True)


async def test_setup_creates_entity_and_device(hass, setup_entry, client) -> None:
    entry = await setup_entry()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY).state == "on"

    ent = er.async_get(hass).async_get(ENTITY)
    assert ent.unique_id == HOST_ID
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id)
    assert device.manufacturer == "Sony Interactive Entertainment"
    assert device.model == "PlayStation 5"
    assert device.sw_version == "13000001"


@pytest.mark.parametrize(
    ("state", "player", "power"),
    [
        (HostState.ON, "on", "on"),
        (HostState.STANDBY, "off", "standby"),  # MediaPlayerState.STANDBY is deprecated
        (HostState.OFF, "off", "off"),
    ],
)
async def test_state_mapping(hass, setup_entry, client, state, player, power) -> None:
    client.state = state
    await setup_entry()
    assert hass.states.get(ENTITY).state == player
    assert hass.states.get(SENSOR).state == power


async def test_off_console_is_off_without_log_noise(hass, setup_entry, client, caplog) -> None:
    client.state = HostState.OFF
    with caplog.at_level(logging.WARNING):
        await setup_entry()
        coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
        for _ in range(3):
            await coordinator.async_refresh()
    assert hass.states.get(ENTITY).state == "off"
    assert not [r for r in caplog.records if r.name.startswith("custom_components.ps5_local")]


async def test_turn_on_and_off(hass, setup_entry, client) -> None:
    client.state = HostState.STANDBY
    await setup_entry()
    await _call(hass, "turn_on")
    assert client.calls == ["wake"]
    assert hass.states.get(ENTITY).state == "on"
    assert hass.states.get(SENSOR).state == "on"
    await _call(hass, "turn_off")
    assert client.calls == ["wake", "standby"]
    assert hass.states.get(ENTITY).state == "off"
    assert hass.states.get(SENSOR).state == "standby"


async def test_turn_off_when_already_off_is_not_an_error(hass, setup_entry, client) -> None:
    client.state = HostState.OFF
    await setup_entry()
    await _call(hass, "turn_off")
    assert hass.states.get(ENTITY).state == "off"


async def test_turn_on_that_does_not_wake_raises_a_clear_error(hass, setup_entry, client) -> None:
    client.state = HostState.OFF

    async def stuck(**_):
        client.calls.append("wake")
        from .conftest import status

        return status(HostState.OFF)

    client.async_wake = stuck
    await setup_entry()
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "turn_on")
    assert err.value.translation_key == "wake_timeout"


async def test_busy_console_gives_a_clear_error_and_no_retry(hass, setup_entry, client) -> None:
    await setup_entry()
    client.command_error = Ps5BusyError("in use")
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "turn_off")
    assert err.value.translation_key == "console_busy"
    assert client.calls == ["standby"]  # exactly one attempt


async def test_revoked_registration_starts_reauth(hass, setup_entry, client) -> None:
    entry = await setup_entry()
    client.command_error = Ps5AuthError("revoked")
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "turn_off")
    assert err.value.translation_key == "registration_revoked"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(
        f["context"]["source"] == "reauth" and f["context"]["entry_id"] == entry.entry_id
        for f in flows
    )


async def test_connection_error_is_reported(hass, setup_entry, client) -> None:
    await setup_entry()
    client.command_error = Ps5ConnectionError("boom")
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "turn_on")
    assert err.value.translation_key == "cannot_reach"


async def test_failed_local_query_makes_the_entity_unavailable(hass, setup_entry, client) -> None:
    await setup_entry()
    client.status_error = Ps5ProtocolError("garbage")
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "unavailable"
    client.status_error = None
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "on"


async def test_restart_reuses_stored_registration_without_pairing(
    hass, setup_entry, client
) -> None:
    entry = await setup_entry()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)  # no pairing asked
    assert hass.states.get(ENTITY).state == "on"


async def test_missing_registration_triggers_reauth(hass, entry, client) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={k: v for k, v in entry.data.items() if k != CONF_REGISTRATION}
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(
        f["context"]["source"] == "reauth"
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )


async def test_stored_registration_and_host_reach_the_client(hass, setup_entry, client) -> None:
    await setup_entry()
    assert client.host == HOST
    assert client.registration == Registration.from_dict(REGISTRATION)
    assert client.kwargs["expected_host_id"] == HOST_ID  # the identity check is wired in


async def test_entry_without_host_id_in_data_still_checks_identity(hass, client) -> None:
    legacy = MockConfigEntry(
        domain=DOMAIN, title="TEST-PS5", unique_id=HOST_ID, data={"host": HOST, "mode": "monitor"}
    )
    legacy.add_to_hass(hass)
    await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done()
    assert client.kwargs["expected_host_id"] == HOST_ID


async def test_lowercase_unique_id_is_migrated(hass, client) -> None:
    legacy = MockConfigEntry(
        domain=DOMAIN,
        title="TEST-PS5",
        unique_id=HOST_ID.lower(),
        data={"host": HOST, "host_id": HOST_ID.lower(), "mode": "monitor"},
    )
    legacy.add_to_hass(hass)
    await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done()
    assert legacy.unique_id == HOST_ID
    assert legacy.data["host_id"] == HOST_ID.lower()  # the device identifier is left as it was


async def test_device_has_the_paired_mac_connection(hass, setup_entry, client) -> None:
    """The ``registered_devices`` DHCP matcher finds the console through this connection."""
    entry = await setup_entry()
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id)
    assert (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff") in device.connections


async def test_restart_with_the_console_off_keeps_the_firmware(hass, setup_entry, client) -> None:
    entry = await setup_entry()
    registry = dr.async_get(hass)
    assert registry.async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id).sw_version
    client.state = HostState.OFF
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    device = registry.async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id)
    assert device.sw_version == "13000001"


async def test_another_device_at_the_saved_address_is_not_this_console(
    hass, setup_entry, client, caplog
) -> None:
    entry = await setup_entry()
    coordinator = entry.runtime_data
    coordinator.off_grace = 0  # skip the grace window: the point is the identity
    client.host_id = "111111111111"
    client.system_version = "99990000"
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(SENSOR).state == "off"
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id)
    assert device.sw_version == "13000001"  # the other device's firmware is not copied
    assert coordinator.last_known.system_version == "13000001"
    assert "another device answers" in caplog.text
    await coordinator.async_refresh()
    assert caplog.text.count("another device answers") == 1  # warned once, not every poll


async def test_firmware_version_is_kept_current(hass, setup_entry, client) -> None:
    entry = await setup_entry()
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id)
    assert device.sw_version == "13000001"
    client.system_version = "15000001"  # firmware update
    await entry.runtime_data.async_refresh()
    device = registry.async_get_device_by_identifier((DOMAIN, HOST_ID), entry.entry_id)
    assert device.sw_version == "15000001"


async def test_a_different_device_at_the_saved_address_gets_no_credentials(
    hass, entry, monkeypatch
) -> None:
    """The real client refuses to send WAKEUP or open a session to another console (SEC-09)."""
    from custom_components.ps5_local import Ps5Client as Real  # noqa: F401  (import check)
    from custom_components.ps5_local.ps5local import Ps5ConnectionError, Registration
    from custom_components.ps5_local.ps5local import client as client_mod

    from .conftest import REGISTRATION, status

    calls: list[str] = []

    async def search(host: str, **_: object):
        return status(HostState.ON, host_id="112233445566")  # not the registered console

    async def standby(*a: object, **k: object) -> None:
        calls.append("session")

    monkeypatch.setattr(client_mod.ddp, "async_search", search)
    monkeypatch.setattr(client_mod, "async_standby", standby)
    real = client_mod.Ps5Client(
        "192.0.2.50", Registration.from_dict(REGISTRATION), expected_host_id="AABBCCDDEEFF"
    )
    with pytest.raises(Ps5ConnectionError):
        await real.async_standby()
    with pytest.raises(Ps5ConnectionError):
        await real.async_wake()
    assert calls == []  # no credentials left this process
