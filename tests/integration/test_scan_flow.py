"""Config flow: find the console by scanning a subnet (the scan itself is mocked)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ps5_local.const import CONF_HOST_ID, DOMAIN
from custom_components.ps5_local.ps5local import (
    DiscoveredConsole,
    Ps5ConnectionError,
    Ps5ScanRangeError,
    Registration,
)

from .conftest import ACCOUNT_ID, HOST, HOST_ID, REGISTRATION, fake_setup, status

SCAN = "custom_components.ps5_local.config_flow.async_scan_subnet"
SEARCH = "custom_components.ps5_local.config_flow.async_search"
REGISTER = "custom_components.ps5_local.config_flow.async_register"
SETUP = "custom_components.ps5_local.async_setup_entry"
SUBNET = "192.0.2.0/24"
OTHER_HOST = "192.0.2.51"
OTHER_ID = "112233445566"


def _console(address: str = HOST, host_id: str = HOST_ID, name: str = "TEST-PS5"):
    return DiscoveredConsole(address=address, status=status(host_id=host_id, host_name=name))


async def _start(hass: HomeAssistant) -> Any:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _submit(hass: HomeAssistant, flow_id: str, data: dict[str, Any], found=None):
    scan = AsyncMock(return_value=found or [])
    search = AsyncMock()
    with patch(SCAN, scan), patch(SEARCH, search):
        result = await hass.config_entries.flow.async_configure(flow_id, data)
    return result, scan, search


async def test_subnet_scan_pick_console_and_pair(hass: HomeAssistant) -> None:
    result = await _start(hass)
    assert set(result["data_schema"].schema) == {"host", "subnet"}  # both optional

    result, scan, search = await _submit(
        hass,
        result["flow_id"],
        {"subnet": f" {SUBNET} "},
        found=[_console(), _console(OTHER_HOST, OTHER_ID, "LIVING-ROOM")],
    )
    scan.assert_awaited_once_with(SUBNET)  # trimmed, nothing else (default rate and timeout)
    search.assert_not_awaited()  # the scan replaces the single-host probe
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "scan_results"
    options = result["data_schema"].schema["console"].config["options"]
    assert options == [
        {"value": HOST, "label": f"TEST-PS5 ({HOST})"},
        {"value": OTHER_HOST, "label": f"LIVING-ROOM ({OTHER_HOST})"},
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"console": OTHER_HOST}
    )
    assert result["step_id"] == "mode"  # same continuation as a typed host: the mode menu
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "control"}
    )
    assert result["step_id"] == "account_manual"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    assert result["step_id"] == "pair"
    assert result["description_placeholders"] == {"name": "LIVING-ROOM"}

    new_registration = Registration.from_dict({**REGISTRATION, "rp_key": "cd" * 16})
    register = AsyncMock(return_value=new_registration)
    with patch(REGISTER, register), patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    register.assert_awaited_once_with(OTHER_HOST, "12345678", ACCOUNT_ID)
    assert result["data"][CONF_HOST] == OTHER_HOST and result["data"][CONF_HOST_ID] == OTHER_ID
    assert result["result"].unique_id == OTHER_ID
    assert ACCOUNT_ID not in str(result["data"])


async def test_scan_without_results_returns_to_the_form(hass: HomeAssistant) -> None:
    result = await _start(hass)
    result, _, _ = await _submit(hass, result["flow_id"], {"subnet": SUBNET}, found=[])
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    assert result["errors"] == {"base": "no_consoles_found"}


async def test_already_configured_consoles_are_excluded(
    hass: HomeAssistant, setup_entry, client
) -> None:
    await setup_entry()  # configures HOST_ID
    result = await _start(hass)
    result, _, _ = await _submit(
        hass,
        result["flow_id"],
        {"subnet": SUBNET},
        found=[_console(), _console(OTHER_HOST, OTHER_ID, "LIVING-ROOM")],
    )
    assert result["step_id"] == "scan_results"
    options = result["data_schema"].schema["console"].config["options"]
    assert [o["value"] for o in options] == [OTHER_HOST]


async def test_only_configured_consoles_found_is_an_error(
    hass: HomeAssistant, setup_entry, client
) -> None:
    await setup_entry()
    result = await _start(hass)
    result, _, _ = await _submit(hass, result["flow_id"], {"subnet": SUBNET}, found=[_console()])
    assert result["step_id"] == "user" and result["errors"] == {"base": "no_consoles_found"}


@pytest.mark.parametrize("subnet", ["not-a-network", "8.8.8.0/24", "10.0.0.0/8", "::1/128"])
async def test_invalid_subnet(hass: HomeAssistant, subnet: str) -> None:
    result = await _start(hass)
    scan = AsyncMock(side_effect=Ps5ScanRangeError("rejected"))  # the library validates the range
    with patch(SCAN, scan):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"subnet": subnet}
        )
    scan.assert_awaited_once_with(subnet)
    assert result["step_id"] == "user" and result["errors"] == {"base": "invalid_subnet"}


async def test_invalid_subnet_is_rejected_by_the_real_validation(hass: HomeAssistant) -> None:
    """No mock: a public range is refused before any packet is sent."""
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"subnet": "8.8.8.0/24"}
    )
    assert result["errors"] == {"base": "invalid_subnet"}


async def test_scan_socket_failure_is_an_unknown_error(hass: HomeAssistant) -> None:
    result = await _start(hass)
    scan = AsyncMock(side_effect=Ps5ConnectionError("no socket"))
    with patch(SCAN, scan):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"subnet": SUBNET}
        )
    assert result["step_id"] == "user" and result["errors"] == {"base": "unknown"}


async def test_both_host_and_subnet(hass: HomeAssistant) -> None:
    result = await _start(hass)
    result, scan, search = await _submit(
        hass, result["flow_id"], {"host": HOST, "subnet": SUBNET}, found=[_console()]
    )
    assert result["step_id"] == "user" and result["errors"] == {"base": "host_or_subnet"}
    scan.assert_not_awaited()
    search.assert_not_awaited()


async def test_host_only_still_works_without_scanning(hass: HomeAssistant) -> None:
    result = await _start(hass)
    scan = AsyncMock()
    with patch(SCAN, scan), patch(SEARCH, AsyncMock(return_value=status())):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST}
        )
    assert result["step_id"] == "mode"  # the mode menu (read-only or full control)
    scan.assert_not_awaited()


async def test_scanned_console_can_be_added_read_only(hass: HomeAssistant) -> None:
    """A console picked from a scan reaches the mode menu, so read-only is offered too."""
    result = await _start(hass)
    found = [DiscoveredConsole(address=HOST, status=status())]
    with patch(SCAN, AsyncMock(return_value=found)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"subnet": "192.0.2.0/24"}
        )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"console": HOST})
    assert result["step_id"] == "mode"
    with patch("custom_components.ps5_local.async_setup_entry", side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "monitor"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["mode"] == "monitor" and "registration" not in result["data"]
