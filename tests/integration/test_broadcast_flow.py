"""Config flow: both fields empty searches this network by broadcast (the search is mocked)."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ps5_local.const import CONF_HOST_ID, DOMAIN
from custom_components.ps5_local.ps5local import (
    MAX_BROADCAST_ADDRESSES,
    DiscoveredConsole,
    Ps5BroadcastAddressError,
    Ps5ConnectionError,
)

from .conftest import HOST, HOST_ID, fake_setup, status

DISCOVER = "custom_components.ps5_local.config_flow.async_discover_broadcast"
ADDRESSES = "custom_components.ps5_local.config_flow.async_get_ipv4_broadcast_addresses"
SCAN = "custom_components.ps5_local.config_flow.async_scan_subnet"
SEARCH = "custom_components.ps5_local.config_flow.async_search"
OTHER_HOST = "192.0.2.51"
OTHER_ID = "112233445566"
BROADCASTS = {IPv4Address("255.255.255.255"), IPv4Address("192.0.2.255")}


def _console(address: str = HOST, host_id: str = HOST_ID, name: str = "TEST-PS5"):
    return DiscoveredConsole(address=address, status=status(host_id=host_id, host_name=name))


async def _start(hass: HomeAssistant) -> Any:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _submit(
    hass: HomeAssistant,
    flow_id: str,
    data: dict[str, Any],
    found: list[DiscoveredConsole] | None = None,
    addresses: set[IPv4Address] = BROADCASTS,
    discover: AsyncMock | None = None,
):
    discover = discover or AsyncMock(return_value=found or [])
    scan, search = AsyncMock(), AsyncMock()
    with (
        patch(DISCOVER, discover),
        patch(ADDRESSES, AsyncMock(return_value=addresses)),
        patch(SCAN, scan),
        patch(SEARCH, search),
    ):
        result = await hass.config_entries.flow.async_configure(flow_id, data)
    return result, discover, scan, search


@pytest.mark.parametrize("data", [{}, {"host": ""}, {"subnet": "  "}, {"host": " ", "subnet": ""}])
async def test_empty_fields_search_this_network_and_pick_a_console(
    hass: HomeAssistant, data: dict[str, str]
) -> None:
    result = await _start(hass)
    result, discover, scan, search = await _submit(
        hass,
        result["flow_id"],
        data,
        found=[_console(), _console(OTHER_HOST, OTHER_ID, "LIVING-ROOM")],
    )
    # One broadcast address per interface, sorted, handed to the library (default timeout)
    discover.assert_awaited_once_with(["192.0.2.255", "255.255.255.255"])
    scan.assert_not_awaited()
    search.assert_not_awaited()
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "scan_results"
    options = result["data_schema"].schema["console"].config["options"]
    assert options == [
        {"value": HOST, "label": f"TEST-PS5 ({HOST})"},
        {"value": OTHER_HOST, "label": f"LIVING-ROOM ({OTHER_HOST})"},
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"console": OTHER_HOST}
    )
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "mode"
    assert result["description_placeholders"] == {"name": "LIVING-ROOM"}

    with patch("custom_components.ps5_local.async_setup_entry", side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "monitor"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["host"] == OTHER_HOST and result["data"][CONF_HOST_ID] == OTHER_ID
    assert result["result"].unique_id == OTHER_ID


async def test_no_consoles_found_explains_the_segment_limit(hass: HomeAssistant) -> None:
    result = await _start(hass)
    result, _, _, _ = await _submit(hass, result["flow_id"], {}, found=[])
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    assert result["errors"] == {"base": "no_consoles_found"}


async def test_already_configured_consoles_are_excluded(
    hass: HomeAssistant, setup_entry, client
) -> None:
    await setup_entry()  # configures HOST_ID
    result = await _start(hass)
    result, _, _, _ = await _submit(
        hass,
        result["flow_id"],
        {},
        found=[_console(), _console(OTHER_HOST, OTHER_ID, "LIVING-ROOM")],
    )
    assert result["step_id"] == "scan_results"
    options = result["data_schema"].schema["console"].config["options"]
    assert [o["value"] for o in options] == [OTHER_HOST]


async def test_an_ignored_console_is_offered_again(hass: HomeAssistant) -> None:
    """Searching is how the user takes back an "Ignore" on the discovery card."""
    ignored = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE, "unique_id": HOST_ID},
        data={"unique_id": HOST_ID, "title": "TEST-PS5"},
    )
    assert ignored["type"] is FlowResultType.CREATE_ENTRY
    result = await _start(hass)
    result, _, _, _ = await _submit(hass, result["flow_id"], {}, found=[_console()])
    assert result["step_id"] == "scan_results"
    options = result["data_schema"].schema["console"].config["options"]
    assert [o["value"] for o in options] == [HOST]


async def test_only_configured_consoles_found_is_an_error(
    hass: HomeAssistant, setup_entry, client
) -> None:
    await setup_entry()
    result = await _start(hass)
    result, _, _, _ = await _submit(hass, result["flow_id"], {}, found=[_console()])
    assert result["step_id"] == "user" and result["errors"] == {"base": "no_consoles_found"}


@pytest.mark.parametrize("error", [Ps5ConnectionError("no socket"), Ps5BroadcastAddressError("x")])
async def test_library_failure_is_an_unknown_error(hass: HomeAssistant, error: Exception) -> None:
    result = await _start(hass)
    result, _, _, _ = await _submit(
        hass, result["flow_id"], {}, discover=AsyncMock(side_effect=error)
    )
    assert result["step_id"] == "user" and result["errors"] == {"base": "unknown"}


async def test_both_fields_are_still_an_error_and_nothing_is_searched(
    hass: HomeAssistant,
) -> None:
    result = await _start(hass)
    result, discover, scan, search = await _submit(
        hass, result["flow_id"], {"host": HOST, "subnet": "192.0.2.0/24"}, found=[_console()]
    )
    assert result["step_id"] == "user" and result["errors"] == {"base": "host_or_subnet"}
    discover.assert_not_awaited()
    scan.assert_not_awaited()
    search.assert_not_awaited()


@pytest.mark.parametrize("data", [{"host": HOST}, {"subnet": "192.0.2.0/24"}])
async def test_a_host_or_a_subnet_does_not_broadcast(
    hass: HomeAssistant, data: dict[str, str]
) -> None:
    result = await _start(hass)
    discover = AsyncMock(return_value=[_console()])
    with (
        patch(DISCOVER, discover),
        patch(SCAN, AsyncMock(return_value=[_console()])),
        patch(SEARCH, AsyncMock(return_value=status())),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    discover.assert_not_awaited()
    assert result["step_id"] in {"mode", "scan_results"}


async def test_the_addresses_come_from_the_network_integration(hass: HomeAssistant) -> None:
    """Without mocking ``network``: the always-present limited broadcast reaches the library."""
    result = await _start(hass)
    discover = AsyncMock(return_value=[_console()])
    with patch(DISCOVER, discover):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    (addresses,) = discover.await_args.args
    assert "255.255.255.255" in addresses
    assert result["step_id"] == "scan_results"


async def test_no_more_addresses_than_the_library_accepts(hass: HomeAssistant) -> None:
    many = {IPv4Address(f"192.0.2.{i}") for i in range(1, 40)} | {IPv4Address("255.255.255.255")}
    result = await _start(hass)
    result, discover, _, _ = await _submit(hass, result["flow_id"], {}, addresses=many)
    (addresses,) = discover.await_args.args
    assert len(addresses) == MAX_BROADCAST_ADDRESSES
    assert result["step_id"] == "user"  # nothing found: back to the form, not a crash
