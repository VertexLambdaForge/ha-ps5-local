"""DHCP discovery: manifest matchers, the discovery flow, and keeping the address current."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ps5_local.const import CONF_HOST_ID, CONF_REGISTRATION, DOMAIN
from custom_components.ps5_local.ps5local import HostState, Ps5ConnectionError, Registration

from .conftest import ACCOUNT_ID, HOST, HOST_ID, REGISTRATION, FakeClient, fake_setup, status

COMPONENT = Path(__file__).resolve().parents[2] / "custom_components" / "ps5_local"
SEARCH = "custom_components.ps5_local.config_flow.async_search"
REGISTER = "custom_components.ps5_local.config_flow.async_register"
SETUP = "custom_components.ps5_local.async_setup_entry"
NEW_REGISTRATION = Registration.from_dict({**REGISTRATION, "rp_key": "cd" * 16})

OUI_RE = re.compile(r"[0-9A-F]{6}\*")
HOSTNAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-?\*|[a-z0-9]+")

DHCP_INFO = DhcpServiceInfo(ip=HOST, hostname="ps5-aabbcc", macaddress="aabbccddeeff")


def _manifest() -> dict[str, Any]:
    return json.loads((COMPONENT / "manifest.json").read_text())  # type: ignore[no-any-return]


async def _discover(
    hass: HomeAssistant, info: DhcpServiceInfo = DHCP_INFO, found: Any = None, exc: Any = None
) -> Any:
    mock = AsyncMock(return_value=found or status(HostState.STANDBY), side_effect=exc)
    with patch(SEARCH, mock):
        return await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
        )


async def _discover_moved(hass: HomeAssistant, info: DhcpServiceInfo, old_host: str) -> Any:
    """Discovery where only ``info.ip`` answers DDP: the previous address is silent."""

    async def search(host: str, **_: Any) -> Any:
        return status(HostState.STANDBY) if host == info.ip else status(HostState.OFF)

    with patch(SEARCH, search):
        return await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
        )


# --- manifest ----------------------------------------------------------------------------------


def test_manifest_matchers_are_well_formed() -> None:
    matchers = _manifest()["dhcp"]
    assert matchers, "the manifest must declare DHCP matchers"
    for matcher in matchers:
        assert len(matcher) == 1, matcher  # one condition per matcher, as in the official one
        ((key, value),) = matcher.items()
        if key == "macaddress":
            # Home Assistant indexes OUI matchers by their first six characters.
            assert OUI_RE.fullmatch(value), f"malformed OUI matcher: {value!r}"
        elif key == "hostname":
            assert HOSTNAME_RE.fullmatch(value), f"malformed hostname matcher: {value!r}"
            assert value == value.lower()  # Home Assistant lowercases the host name it matches
        else:
            assert (key, value) == ("registered_devices", True), matcher


def test_manifest_matchers_are_ps5_only_and_unique() -> None:
    matchers = _manifest()["dhcp"]
    text = json.dumps(matchers).lower()
    assert "ps4" not in text and "ps3" not in text
    assert {"hostname": "ps5-*"} in matchers
    assert any("macaddress" in m for m in matchers)
    dumped = [json.dumps(m, sort_keys=True) for m in matchers]
    assert len(dumped) == len(set(dumped))
    macs = [m["macaddress"] for m in matchers if "macaddress" in m]
    # `09E29*` (5 hex digits) is the malformed OUI of the official integration; the real one
    # is `709E29*` and must be present.
    assert "09E29*" not in macs and "709E29*" in macs


def test_manifest_keys_follow_the_hassfest_order() -> None:
    keys = list(_manifest())
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])


# --- discovery flow ----------------------------------------------------------------------------


async def test_discovery_confirm_and_full_pairing(hass: HomeAssistant) -> None:
    result = await _discover(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"name": "TEST-PS5", "host": HOST}
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == HOST_ID
    assert flow["context"]["title_placeholders"] == {"name": "TEST-PS5", "host": HOST}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert (
        result["type"] is FlowResultType.MENU and result["step_id"] == "mode"
    )  # read-only or full
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "control"}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "account_manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_id": ACCOUNT_ID}
    )
    assert result["step_id"] == "pair"

    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register), patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"pin": "12345678"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "TEST-PS5"
    register.assert_awaited_once_with(HOST, "12345678", ACCOUNT_ID)
    data = result["data"]
    assert data[CONF_HOST] == HOST and data[CONF_HOST_ID] == HOST_ID
    assert data[CONF_REGISTRATION] == NEW_REGISTRATION.to_dict()
    assert set(data) == {
        CONF_HOST,
        CONF_HOST_ID,
        CONF_REGISTRATION,
        "mode",
    }  # no PIN, no account ID
    assert data["mode"] == "full"
    assert result["result"].unique_id == HOST_ID


async def test_discovery_offers_the_psn_account_when_available(
    hass: HomeAssistant, fake_psn_integration: None
) -> None:
    psn = MockConfigEntry(
        domain="playstation_network", unique_id=ACCOUNT_ID, title="Player", data={"npsso": "x"}
    )
    psn.add_to_hass(hass)
    psn.mock_state(hass, config_entries.ConfigEntryState.LOADED)
    result = await _discover(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "control"}
    )
    assert result["step_id"] == "account"


async def test_discovered_ps4_is_rejected(hass: HomeAssistant) -> None:
    result = await _discover(hass, found=status(host_type="PS4"))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "not_ps5"
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


@pytest.mark.parametrize(
    ("found", "exc"),
    [(None, Ps5ConnectionError("no answer")), (status(HostState.OFF), None)],
    ids=["connection-error", "no-reply"],
)
async def test_unanswered_discovery_aborts(
    hass: HomeAssistant, found: Any, exc: Exception | None
) -> None:
    result = await _discover(hass, found=found, exc=exc)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "cannot_connect"
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_discovery_without_a_host_id_aborts_as_unknown(hass: HomeAssistant) -> None:
    result = await _discover(hass, found=status(host_id=None))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "unknown"


async def test_discovery_with_a_non_ipv4_address_never_probes(hass: HomeAssistant) -> None:
    info = DhcpServiceInfo(ip="2001:db8::1", hostname="ps5-aabbcc", macaddress="aabbccddeeff")
    search = AsyncMock(return_value=status())
    with patch(SEARCH, search):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
        )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "cannot_connect"
    search.assert_not_awaited()


async def test_discovery_probes_the_announced_address(hass: HomeAssistant) -> None:
    info = DhcpServiceInfo(ip="192.0.2.77", hostname="ps5-aabbcc", macaddress="aabbccddeeff")
    search = AsyncMock(return_value=status())
    with patch(SEARCH, search):
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
        )
    search.assert_awaited_once_with("192.0.2.77")


# --- no noise ----------------------------------------------------------------------------------


async def test_second_discovery_of_the_same_console_does_not_duplicate(
    hass: HomeAssistant,
) -> None:
    first = await _discover(hass)
    assert first["type"] is FlowResultType.FORM
    second = await _discover(hass, DhcpServiceInfo(HOST, "ps5-aabbcc", "aabbccddeeff"))
    assert second["type"] is FlowResultType.ABORT and second["reason"] == "already_in_progress"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["flow_id"] for f in flows] == [first["flow_id"]]


async def test_ignored_console_is_not_offered_again(hass: HomeAssistant) -> None:
    result = await _discover(hass)
    ignored = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE, "unique_id": HOST_ID},
        data={"unique_id": HOST_ID, "title": "TEST-PS5"},
    )
    assert ignored["type"] is FlowResultType.CREATE_ENTRY
    with pytest.raises(UnknownFlow):  # ignoring also closes the pending discovery
        hass.config_entries.flow.async_get(result["flow_id"])
    again = await _discover(hass)
    assert again["type"] is FlowResultType.ABORT and again["reason"] == "already_configured"
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.source == config_entries.SOURCE_IGNORE


async def test_known_console_with_a_new_address_is_moved_only_after_confirmation(
    hass: HomeAssistant, setup_entry: Any, client: FakeClient
) -> None:
    entry = await setup_entry()
    assert client.host == HOST
    first_runtime = entry.runtime_data

    info = DhcpServiceInfo(ip="192.0.2.77", hostname="ps5-aabbcc", macaddress="aabbccddeeff")
    result = await _discover_moved(hass, info, old_host=HOST)  # the old address went silent
    await hass.async_block_till_done()

    # A discovery card asks; nothing moved yet.
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "address_change"
    assert result["description_placeholders"] == {
        "name": "TEST-PS5",
        "old_host": HOST,
        "host": "192.0.2.77",
    }
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["title_placeholders"] == {"name": "TEST-PS5", "host": "192.0.2.77"}
    assert entry.data[CONF_HOST] == HOST and client.host == HOST

    with patch(SEARCH, AsyncMock(return_value=status(HostState.STANDBY))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT and result["reason"] == "address_updated"
    assert entry.data[CONF_HOST] == "192.0.2.77"
    assert entry.data[CONF_REGISTRATION] == REGISTRATION  # pairing untouched
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.runtime_data is not first_runtime  # reloaded
    assert client.host == "192.0.2.77"  # and the new client talks to the new address
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_address_change_is_refused_if_another_console_answers_at_confirmation(
    hass: HomeAssistant, setup_entry: Any, client: FakeClient
) -> None:
    entry = await setup_entry()
    info = DhcpServiceInfo(ip="192.0.2.77", hostname="ps5-aabbcc", macaddress="aabbccddeeff")
    result = await _discover_moved(hass, info, old_host=HOST)
    with patch(SEARCH, AsyncMock(return_value=status(host_id="111111111111"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_device"
    assert entry.data[CONF_HOST] == HOST


async def test_known_console_at_the_same_address_is_not_reloaded(
    hass: HomeAssistant, setup_entry: Any, client: FakeClient
) -> None:
    entry = await setup_entry()
    runtime = entry.runtime_data
    result = await _discover(hass)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.runtime_data is runtime


# --- translations ------------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["en", "es"])
def test_discovery_strings_exist(language: str) -> None:
    config = json.loads((COMPONENT / "translations" / f"{language}.json").read_text())["config"]
    confirm = config["step"]["discovery_confirm"]
    assert "{name}" in confirm["description"] and "{host}" in confirm["description"]
    assert confirm["title"]
    for reason in (
        "already_configured",
        "already_in_progress",
        "cannot_connect",
        "not_ps5",
        "address_updated",
        "address_conflict",
        "wrong_device",
    ):
        assert config["abort"][reason], reason
    change = config["step"]["address_change"]
    for placeholder in ("{name}", "{host}", "{old_host}"):
        assert placeholder in change["description"]
    assert config["abort"]["unknown"]
    assert "{name}" in config["flow_title"]


async def test_discovery_can_be_added_as_read_only(hass: HomeAssistant) -> None:
    """DHCP discovery joins the common setup at the mode menu, so read-only is offered too."""
    result = await _discover(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    register = AsyncMock(return_value=NEW_REGISTRATION)
    with patch(REGISTER, register), patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "monitor"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: HOST, CONF_HOST_ID: HOST_ID, "mode": "monitor"}
    register.assert_not_awaited()


async def test_manual_add_is_not_blocked_by_an_unattended_discovery(hass: HomeAssistant) -> None:
    """An unconfirmed discovery card must not make a typed address abort as in progress."""
    discovery = await _discover(hass)
    assert discovery["step_id"] == "discovery_confirm"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(SEARCH, AsyncMock(return_value=status(HostState.STANDBY))):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "mode"

    with patch(SETUP, side_effect=fake_setup):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "monitor"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []  # stale card gone


# --- a spoofed announcement must not hijack a paired console (SEC-01) --------------------------


@pytest.mark.parametrize("mode", ["full", "monitor"])
async def test_spoofed_announcement_never_moves_a_console_by_itself(
    hass: HomeAssistant, client: FakeClient, mode: str
) -> None:
    """MAC = host-id is public, and monitor entries have no MAC: only the user can move it."""
    data: dict[str, Any] = {CONF_HOST: HOST, CONF_HOST_ID: HOST_ID}
    data.update({"mode": "monitor"} if mode == "monitor" else {CONF_REGISTRATION: REGISTRATION})
    entry = MockConfigEntry(domain=DOMAIN, title="TEST-PS5", unique_id=HOST_ID, data=data)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The attacker copies the host-id (and so the MAC) and answers while the console is silent.
    spoof = DhcpServiceInfo(ip="192.0.2.99", hostname="ps5-aabbcc", macaddress="aabbccddeeff")
    result = await _discover_moved(hass, spoof, old_host=HOST)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "address_change"
    assert entry.data[CONF_HOST] == HOST and client.host == HOST  # nothing was redirected


async def test_lowercase_host_id_is_still_the_known_console(
    hass: HomeAssistant, setup_entry: Any, client: FakeClient
) -> None:
    """Same console, other spelling: never a second entry or a "new console" card."""
    entry = await setup_entry()
    info = DhcpServiceInfo(ip="192.0.2.66", hostname="ps5-aabbcc", macaddress="aabbccddeeff")

    async def search(host: str, **_: Any) -> Any:
        return (
            status(HostState.STANDBY, host_id=HOST_ID.lower())
            if host == info.ip
            else status(HostState.OFF)
        )

    with patch(SEARCH, search):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
        )
    assert result["step_id"] == "address_change"  # recognised as the configured console
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.data[CONF_HOST] == HOST


async def test_console_names_cannot_add_markdown_to_the_card(hass: HomeAssistant) -> None:
    name = "![](http://203.0.113.9/b.png)[Pair here](https://example.invalid/p)"
    result = await _discover(hass, found=status(HostState.STANDBY, host_name=name))
    shown = result["description_placeholders"]["name"]
    assert "](" not in shown and "![" not in shown  # every bracket is escaped
    assert shown == (
        "\\!\\[\\]\\(http://203.0.113.9/b.png\\)\\[Pair here\\]\\(https://example.invalid/p\\)"
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["description_placeholders"]["name"] == shown  # the mode menu too


async def test_dhcp_does_not_move_a_console_that_still_answers_at_its_address(
    hass: HomeAssistant, setup_entry: Any, client: FakeClient
) -> None:
    entry = await setup_entry()
    # right MAC (from the pairing) but the old address still answers as this console
    info = DhcpServiceInfo(ip="192.0.2.77", hostname="ps5-aabbcc", macaddress="aabbccddeeff")
    result = await _discover(hass, info)  # every address answers with the same host-id
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "address_conflict"
    assert entry.data[CONF_HOST] == HOST
