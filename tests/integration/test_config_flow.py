"""Config flow: setup, PSN account discovery, errors, reauth, reconfigure, options."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ps5_local.const import (
    CONF_HOST_ID,
    CONF_REGISTRATION,
    CONF_SCAN_INTERVAL,
    DOMAIN,
)
from custom_components.ps5_local.ps5local import (
    HostState,
    Ps5ConnectionError,
    Ps5ProtocolError,
    Ps5RegistrationError,
    Registration,
)

from .conftest import ACCOUNT_ID, HOST, HOST_ID, REGISTRATION, fake_setup, status

SEARCH = "custom_components.ps5_local.config_flow.async_search"
REGISTER = "custom_components.ps5_local.config_flow.async_register"
SETUP = "custom_components.ps5_local.async_setup_entry"
NEW_REGISTRATION = Registration.from_dict({**REGISTRATION, "rp_key": "cd" * 16})


def _psn_entry(hass, unique_id=ACCOUNT_ID, title="MyOnlineId", loaded=True):
    entry = MockConfigEntry(
        domain="playstation_network", unique_id=unique_id, title=title, data={"npsso": "SECRET"}
    )
    entry.add_to_hass(hass)
    if loaded:
        entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _submit_host(hass, flow_id, host=HOST, found=None, mode="control"):
    """Submit the address and, if the mode menu appears, pick ``mode`` (full control by default)."""
    with patch(SEARCH, AsyncMock(return_value=found or status(HostState.STANDBY))):
        result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: host})
    if result["type"] is FlowResultType.MENU:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": mode}
        )
    return result


async def test_full_flow_with_manual_account(hass: HomeAssistant) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    result = await _submit_host(hass, result["flow_id"])
    assert result["step_id"] == "account_manual"  # no PSN integration -> ask the user

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": " 1234567890123456789 "}
    )
    assert result["step_id"] == "pair"

    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register), patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "1234 5678"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "TEST-PS5"
    register.assert_awaited_once_with(HOST, "12345678", ACCOUNT_ID)  # normalized, spaces removed
    data = result["data"]
    assert data[CONF_HOST] == HOST and data[CONF_HOST_ID] == HOST_ID
    assert data[CONF_REGISTRATION] == NEW_REGISTRATION.to_dict()
    assert ACCOUNT_ID not in str(data) and "pin" not in data  # neither the ID nor the PIN is stored
    assert result["result"].unique_id == HOST_ID


async def test_psn_account_is_found_and_selected(hass: HomeAssistant, fake_psn_integration) -> None:
    _psn_entry(hass)
    result = await _start(hass)
    result = await _submit_host(hass, result["flow_id"])
    assert result["step_id"] == "account"
    options = result["data_schema"].schema["account"].config["options"]
    assert options == [{"value": ACCOUNT_ID, "label": "MyOnlineId"}]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account": ACCOUNT_ID}
    )
    assert result["step_id"] == "pair"
    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register), patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    register.assert_awaited_once_with(HOST, "12345678", ACCOUNT_ID)  # only the PIN was typed
    assert "SECRET" not in str(result["data"])  # the NPSSO of the PSN entry is never read


@pytest.mark.parametrize("kw", [{"loaded": False}, {"unique_id": "not-a-number"}])
async def test_unusable_psn_entry_falls_back_to_manual(
    hass: HomeAssistant, fake_psn_integration, kw
) -> None:
    _psn_entry(hass, **kw)
    result = await _submit_host(hass, (await _start(hass))["flow_id"])
    assert result["step_id"] == "account_manual"


async def test_typed_account_id_overrides_the_selection(
    hass: HomeAssistant, fake_psn_integration
) -> None:
    _psn_entry(hass)
    result = await _submit_host(hass, (await _start(hass))["flow_id"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account": ACCOUNT_ID, "account_id": "77"}
    )
    assert result["step_id"] == "pair"
    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register), patch(SETUP, side_effect=fake_setup):
        await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "12345678"})
    register.assert_awaited_once_with(HOST, "12345678", "77")


async def test_invalid_typed_account_id_is_reported(
    hass: HomeAssistant, fake_psn_integration
) -> None:
    _psn_entry(hass)
    result = await _submit_host(hass, (await _start(hass))["flow_id"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account": ACCOUNT_ID, "account_id": "abc"}
    )
    assert result["step_id"] == "account" and result["errors"] == {
        "account_id": "invalid_account_id"
    }


async def test_manual_account_id_must_be_numeric(hass: HomeAssistant) -> None:
    result = await _submit_host(hass, (await _start(hass))["flow_id"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": "my-online-id"}
    )
    assert result["errors"] == {"account_id": "invalid_account_id"}


@pytest.mark.parametrize(
    ("found", "exc", "error"),
    [
        (status(HostState.OFF), None, "cannot_connect"),
        (status(host_type="PS4"), None, "not_ps5"),
        (None, Ps5ConnectionError("no socket"), "cannot_connect"),
        (None, Ps5ProtocolError("junk"), "unknown"),
    ],
)
async def test_user_step_errors_then_recovers(hass: HomeAssistant, found, exc, error) -> None:
    result = await _start(hass)
    with patch(SEARCH, AsyncMock(return_value=found, side_effect=exc)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": error}
    result = await _submit_host(hass, result["flow_id"])  # recovers
    assert result["step_id"] == "account_manual"


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (
            Ps5RegistrationError("console rejected the registration (HTTP 403: invalid PIN)"),
            "registration_failed",
        ),
        (Ps5ConnectionError("no probe answer"), "pair_not_ready"),
        (Ps5ProtocolError("junk"), "unknown"),
    ],
)
async def test_pair_errors_then_success(hass: HomeAssistant, exc, error) -> None:
    result = await _submit_host(hass, (await _start(hass))["flow_id"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    with patch(REGISTER, AsyncMock(side_effect=exc)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["step_id"] == "pair" and result["errors"] == {"base": error}
    with (
        patch(REGISTER, AsyncMock(return_value=NEW_REGISTRATION)),
        patch(SETUP, side_effect=fake_setup),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_typing_a_new_address_for_a_configured_console_updates_it(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    with patch(SETUP, side_effect=fake_setup):
        result = await _submit_host(hass, (await _start(hass))["flow_id"], host="192.0.2.99")
        await hass.async_block_till_done()
    # The user is told the address changed, instead of a bare "already configured".
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "address_updated"
    assert entry.data[CONF_HOST] == "192.0.2.99"


async def test_typing_the_same_address_of_a_configured_console_aborts(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    result = await _submit_host(hass, (await _start(hass))["flow_id"], host=HOST)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


# --- reauth ----------------------------------------------------------------------------------


async def test_reauth_pairs_again_and_keeps_the_entry(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    # flow_title is "{name} ({host})": without host the frontend shows a translation error.
    assert flow["context"]["title_placeholders"] == {"name": "TEST-PS5", "host": HOST}
    with patch(SEARCH, AsyncMock(return_value=status())):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "account_manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    with (
        patch(REGISTER, AsyncMock(return_value=NEW_REGISTRATION)),
        patch(SETUP, side_effect=fake_setup),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data[CONF_REGISTRATION] == NEW_REGISTRATION.to_dict()
    assert entry.data[CONF_HOST] == HOST and len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reauth_aborts_if_the_address_is_another_console(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch(SEARCH, AsyncMock(return_value=status(host_id="112233445566"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_device"


async def test_reauth_with_unreachable_console_shows_an_error(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch(SEARCH, AsyncMock(return_value=status(HostState.OFF))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reauth_confirm" and result["errors"] == {"base": "cannot_connect"}


# --- reconfigure and options ----------------------------------------------------------------


async def test_reconfigure_changes_the_host(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch(SEARCH, AsyncMock(return_value=status())), patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.60"}
        )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "192.0.2.60"


async def test_reconfigure_rejects_another_console(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch(SEARCH, AsyncMock(return_value=status(host_id="112233445566"))):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.60"}
        )
    assert result["errors"] == {"base": "wrong_device"} and entry.data[CONF_HOST] == HOST


async def test_options_change_the_polling_interval(
    hass: HomeAssistant, setup_entry, client
) -> None:
    entry = await setup_entry()
    coordinator = entry.runtime_data
    assert coordinator.update_interval.total_seconds() == 5
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 12}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SCAN_INTERVAL] == 12
    assert entry.runtime_data.update_interval.total_seconds() == 12  # reloaded with the new value


@pytest.mark.parametrize("pin", ["", "1234567", "123456789", "abcdefgh", "١٢٣٤٥٦٧٨"])
async def test_invalid_pin_is_rejected_without_contacting_the_console(
    hass: HomeAssistant, pin: str
) -> None:
    result = await _submit_host(hass, (await _start(hass))["flow_id"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": pin})
    assert result["step_id"] == "pair" and result["errors"] == {"base": "invalid_pin"}
    register.assert_not_awaited()


@pytest.mark.parametrize("host", ["ps5.local", "localhost", "999.1.1.1", "::1", "192.168.1"])
async def test_host_must_be_an_ipv4_address(hass: HomeAssistant, host: str) -> None:
    result = await _start(hass)
    search = AsyncMock()
    with patch(SEARCH, search):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )
    assert result["errors"] == {"base": "invalid_host"}
    search.assert_not_awaited()


async def test_host_is_normalized_and_stored(hass: HomeAssistant) -> None:
    result = await _submit_host(
        hass, (await _start(hass))["flow_id"], host="  192.0.2.050 ".replace("050", "50")
    )
    assert result["step_id"] == "account_manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    with (
        patch(REGISTER, AsyncMock(return_value=NEW_REGISTRATION)),
        patch(SETUP, side_effect=fake_setup),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["data"][CONF_HOST] == "192.0.2.50"


async def test_reconfigure_rejects_a_host_name(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "ps5.local"}
    )
    assert result["errors"] == {"base": "invalid_host"} and entry.data[CONF_HOST] == HOST
