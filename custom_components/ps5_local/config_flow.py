"""Config flow: console IP -> mode -> (PSN account (auto or manual) -> PIN -> registration)."""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Mapping
from typing import Any

import probatio as vol
from homeassistant.components.network import async_get_ipv4_broadcast_addresses
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    CONF_HOST_ID,
    CONF_MODE,
    CONF_REGISTRATION,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    HOST_TYPE_PS5,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    MODE_FULL,
    MODE_MONITOR,
    entry_mode,
)
from .ps5local import (
    MAX_BROADCAST_ADDRESSES,
    DiscoveredConsole,
    HostState,
    HostStatus,
    Ps5ConnectionError,
    Ps5Error,
    Ps5RegistrationError,
    Ps5ScanRangeError,
    async_discover_broadcast,
    async_register,
    async_scan_subnet,
    async_search,
)
from .psn_account import PSN_DOMAIN, find_psn_accounts, normalize_account_id

_LOGGER = logging.getLogger(__name__)

_PIN_RE = re.compile(r"[0-9]{8}")


def normalize_host(value: str) -> str | None:
    """Return the canonical IPv4 address, or ``None``.

    DDP replies are matched against the address string we sent to, so host names (and other
    spellings of the same address) would silently look like an unreachable console.
    """
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return str(address) if address.version == 4 else None


CONF_ACCOUNT = "account"
CONF_ACCOUNT_ID = "account_id"
CONF_PIN = "pin"
CONF_SUBNET = "subnet"
CONF_CONSOLE = "console"


class Ps5ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup, reauthentication and reconfiguration of a console."""

    VERSION = 1

    def __init__(self) -> None:
        self._host: str = ""
        self._host_id: str = ""
        self._name: str = "PS5"
        self._account_id: str = ""
        self._scan_results: dict[str, DiscoveredConsole] = {}

    # --- helpers ---------------------------------------------------------------------------

    async def _probe(self, host: str) -> tuple[HostStatus | None, str | None]:
        """Ask the console for its status. Returns ``(status, error_key)``."""
        try:
            status = await async_search(host)
        except Ps5ConnectionError:
            return None, "cannot_connect"
        except Ps5Error:
            return None, "unknown"
        if status.state is HostState.OFF:
            return None, "cannot_connect"
        if status.host_type != HOST_TYPE_PS5:
            return None, "not_ps5"
        if not status.host_id:
            return None, "unknown"
        return status, None

    # --- first setup -----------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host_text = (user_input.get(CONF_HOST) or "").strip()
            subnet_text = (user_input.get(CONF_SUBNET) or "").strip()
            if host_text and subnet_text:
                return self._show_user_form(user_input, {"base": "host_or_subnet"})
            if not host_text and not subnet_text:  # no hint: look in this network segment
                return await self._discover_broadcast(user_input)
            if subnet_text:
                return await self._scan_subnet(subnet_text, user_input)
            host = normalize_host(user_input[CONF_HOST])
            if host is None:
                errors["base"] = "invalid_host"
                status = None
            else:
                status, error = await self._probe(host)
                if status is None:
                    errors["base"] = error or "unknown"
            if status is not None and host is not None:
                return await self._continue_setup(host, status)
        return self._show_user_form(user_input, errors)

    def _show_user_form(
        self, user_input: dict[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(CONF_HOST): str, vol.Optional(CONF_SUBNET): str}),
                user_input,
            ),
            errors=errors,
        )

    async def _continue_setup(self, host: str, status: HostStatus) -> ConfigFlowResult:
        """Common continuation once a PS5 was found at ``host`` (typed or picked from a scan).

        Fixes the unique ID (aborting if already configured, which also refreshes the address
        of a known console) and the console details, then goes to the mode menu. Every way of
        finding a console that is not DHCP discovery ends here.
        """
        assert status.host_id is not None
        # raise_on_progress=False: a discovery card left unattended (or a forgotten flow) must
        # not make a manual add abort with `already_in_progress`; HA closes the stale flow.
        await self.async_set_unique_id(status.host_id, raise_on_progress=False)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        self._host, self._host_id = host, status.host_id
        self._name = status.host_name or "PS5"
        return await self.async_step_mode()

    async def async_step_mode(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose between full control (pairing) and read-only state."""
        return self.async_show_menu(
            step_id="mode",
            menu_options=["control", "monitor"],
            description_placeholders={"name": self._name},
        )

    async def async_step_control(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Full control: pair with the console (account, then PIN)."""
        return await self.async_step_account()

    async def async_step_monitor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read-only: DDP needs no credentials, so the entry is created without pairing."""
        data = {CONF_HOST: self._host, CONF_HOST_ID: self._host_id, CONF_MODE: MODE_MONITOR}
        return self.async_create_entry(title=self._name, data=data)

    # --- DHCP discovery --------------------------------------------------------------------

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """A Sony device got a DHCP lease: offer it if it is a PS5, or refresh a known one.

        Sony's OUIs are shared with the PS4, so the matcher alone proves nothing: ask the
        console itself (DDP) before showing anything to the user.
        """
        host = normalize_host(discovery_info.ip)
        if host is None:
            return self.async_abort(reason="cannot_connect")
        status, error = await self._probe(host)
        if status is None:
            return self.async_abort(reason=error or "unknown")
        assert status.host_id is not None
        # Also covers an already running discovery of the same console (already_in_progress)
        # and one the user ignored (already_configured). A known console that moved gets its
        # address updated and is reloaded.
        await self.async_set_unique_id(status.host_id)
        if (known := self._known_entry(status.host_id)) is not None:
            if (
                reason := await self._refuse_address_change(known, host, discovery_info)
            ) is not None:
                return self.async_abort(reason=reason)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        self._host, self._host_id = host, status.host_id
        self._name = status.host_name or "PS5"
        self.context["title_placeholders"] = {"name": self._name, "host": host}
        return await self.async_step_discovery_confirm()

    def _known_entry(self, host_id: str) -> ConfigEntry | None:
        return self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, host_id)

    async def _refuse_address_change(
        self, entry: ConfigEntry, new_host: str, info: DhcpServiceInfo
    ) -> str | None:
        """Decide whether a DHCP announcement may move a configured console to ``new_host``.

        DHCP and DDP are unauthenticated: anyone on the segment can announce a Sony hostname and
        answer DDP with the console's ``host-id``. Moving a paired console to such an address
        would hand it the pairing keys on the next command, so the move only happens when the
        DHCP MAC equals the one the console reported when it was paired and the old address no
        longer answers as this console. Returns an abort reason, or ``None`` to allow the update.
        """
        old_host = entry.data.get(CONF_HOST)
        if old_host == new_host:
            return None
        stored_mac = (entry.data.get(CONF_REGISTRATION) or {}).get("mac")
        if stored_mac and format_mac(info.macaddress) != format_mac(stored_mac):
            _LOGGER.warning("ignoring a DHCP announcement whose MAC is not the paired console's")
            return "dhcp_mismatch"
        if old_host:
            old_status, _ = await self._probe(old_host)
            if old_status is not None and old_status.host_id == entry.unique_id:
                return "address_conflict"
        return None

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the user to confirm adding the discovered console."""
        if user_input is None:
            return self.async_show_form(
                step_id="discovery_confirm",
                description_placeholders={"name": self._name, "host": self._host},
            )
        # Host, host ID and name are already set: join the common setup at the mode menu.
        return await self.async_step_mode()

    # --- subnet scan and broadcast search ----------------------------------------------------

    async def _scan_subnet(self, cidr: str, user_input: dict[str, Any]) -> ConfigFlowResult:
        try:
            found = await async_scan_subnet(cidr)
        except Ps5ScanRangeError:
            return self._show_user_form(user_input, {"base": "invalid_subnet"})
        except Ps5Error as err:
            _LOGGER.debug("subnet scan failed: %s", err)
            return self._show_user_form(user_input, {"base": "unknown"})
        return await self._offer_found(found, user_input)

    async def _discover_broadcast(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Search this network segment with a DDP broadcast on every interface of the host."""
        addresses = sorted(await async_get_ipv4_broadcast_addresses(self.hass))
        try:
            found = await async_discover_broadcast(
                [str(address) for address in addresses[:MAX_BROADCAST_ADDRESSES]]
            )
        except Ps5Error as err:
            _LOGGER.debug("broadcast search failed: %s", err)
            return self._show_user_form(user_input, {"base": "unknown"})
        return await self._offer_found(found, user_input)

    async def _offer_found(
        self, found: list[DiscoveredConsole], user_input: dict[str, Any]
    ) -> ConfigFlowResult:
        """Show the consoles a search found, without the ones that are already configured."""
        configured = self._async_current_ids()
        self._scan_results = {c.address: c for c in found if c.host_id not in configured}
        if not self._scan_results:
            return self._show_user_form(user_input, {"base": "no_consoles_found"})
        return await self.async_step_scan_results()

    async def async_step_scan_results(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick one of the consoles found by the subnet scan or the broadcast search."""
        if user_input is not None:
            console = self._scan_results.get(user_input[CONF_CONSOLE])
            if console is not None:
                return await self._continue_setup(console.address, console.status)
        options = [
            SelectOptionDict(value=c.address, label=f"{c.host_name or 'PS5'} ({c.address})")
            for c in self._scan_results.values()
        ]
        return self.async_show_form(
            step_id="scan_results",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CONSOLE, default=options[0]["value"]): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the PSN account of the official integration (or type another ID)."""
        accounts = find_psn_accounts(self.hass.config_entries.async_entries(PSN_DOMAIN))
        if not accounts:
            return await self.async_step_account_manual()
        errors: dict[str, str] = {}
        if user_input is not None:
            typed = (user_input.get(CONF_ACCOUNT_ID) or "").strip()
            account_id: str | None
            if typed:  # a typed ID wins over the selection
                account_id = normalize_account_id(typed)
            else:
                account_id = user_input[CONF_ACCOUNT]
            if account_id is None:
                errors[CONF_ACCOUNT_ID] = "invalid_account_id"
            else:
                self._account_id = account_id
                return await self.async_step_pair()
        options = [SelectOptionDict(value=a.account_id, label=a.title) for a in accounts]
        return self.async_show_form(
            step_id="account",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ACCOUNT, default=accounts[0].account_id): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    ),
                    vol.Optional(CONF_ACCOUNT_ID): str,
                }
            ),
            errors=errors,
        )

    async def async_step_account_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            account_id = normalize_account_id(user_input[CONF_ACCOUNT_ID])
            if account_id is None:
                errors[CONF_ACCOUNT_ID] = "invalid_account_id"
            else:
                self._account_id = account_id
                return await self.async_step_pair()
        return self.async_show_form(
            step_id="account_manual",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_ACCOUNT_ID): str}), user_input
            ),
            errors=errors,
        )

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the 8-digit PIN shown on the console and register."""
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = user_input[CONF_PIN].strip().replace(" ", "")
            if _PIN_RE.fullmatch(pin) is None:
                return self.async_show_form(
                    step_id="pair",
                    data_schema=vol.Schema({vol.Required(CONF_PIN): str}),
                    errors={"base": "invalid_pin"},
                    description_placeholders={"name": self._name},
                )
            try:
                registration = await async_register(self._host, pin, self._account_id)
            except Ps5RegistrationError as err:
                _LOGGER.debug("registration rejected: %s", err)
                errors["base"] = "registration_failed"
            except Ps5ConnectionError as err:
                _LOGGER.debug("registration connection problem: %s", err)
                errors["base"] = "pair_not_ready"
            except Ps5Error as err:
                _LOGGER.debug("registration protocol problem: %s", err)
                errors["base"] = "unknown"
            else:
                data = {
                    CONF_HOST: self._host,
                    CONF_HOST_ID: self._host_id,
                    CONF_MODE: MODE_FULL,
                    CONF_REGISTRATION: registration.to_dict(),
                }
                if self.source == SOURCE_RECONFIGURE:  # upgrade of a read-only entry
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(), data_updates=data, reason="paired"
                    )
                if self.source == SOURCE_REAUTH:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(), data_updates=data
                    )
                return self.async_create_entry(title=registration.nickname or self._name, data=data)
        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema({vol.Required(CONF_PIN): str}),
            errors=errors,
            description_placeholders={"name": self._name},
        )

    # --- reauthentication ------------------------------------------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The console revoked our registration: pair again."""
        entry = self._get_reauth_entry()
        if entry_mode(entry.data) == MODE_MONITOR:  # nothing is paired, so nothing can be revoked
            return self.async_abort(reason="reauth_not_needed")
        self._host = entry.data[CONF_HOST]
        self._host_id = entry.data.get(CONF_HOST_ID) or entry.unique_id or ""
        self._name = entry.title
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                description_placeholders={"name": self._name, "host": self._host},
            )
        status, error = await self._probe(self._host)
        if status is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                errors={"base": error or "unknown"},
                description_placeholders={"name": self._name, "host": self._host},
            )
        if status.host_id != self._host_id:
            return self.async_abort(reason="wrong_device")
        return await self.async_step_account()

    # --- reconfigure (new IP) --------------------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read-only entries choose between a new address and pairing; full ones, the address."""
        if entry_mode(self._get_reconfigure_entry().data) == MODE_MONITOR:
            return await self.async_step_reconfigure_menu()
        return await self.async_step_reconfigure_address(user_input)

    async def async_step_reconfigure_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="reconfigure_menu",
            menu_options=["reconfigure_address", "reconfigure_pair"],
        )

    async def async_step_reconfigure_address(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = normalize_host(user_input[CONF_HOST])
            status: HostStatus | None = None
            error: str | None = "invalid_host"
            if host is not None:
                status, error = await self._probe(host)
            if status is None:
                errors["base"] = error or "unknown"
            elif status.host_id != (entry.data.get(CONF_HOST_ID) or entry.unique_id):
                errors["base"] = "wrong_device"
            else:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_HOST: host})
        return self.async_show_form(
            step_id="reconfigure_address",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_HOST): str}),
                user_input or {CONF_HOST: entry.data[CONF_HOST]},
            ),
            errors=errors,
        )

    async def async_step_reconfigure_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Upgrade a read-only entry to full control: check the console, then account and PIN."""
        entry = self._get_reconfigure_entry()
        self._host = entry.data[CONF_HOST]
        self._host_id = entry.data.get(CONF_HOST_ID) or entry.unique_id or ""
        self._name = entry.title
        placeholders = {"name": self._name}
        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure_pair", description_placeholders=placeholders
            )
        status, error = await self._probe(self._host)
        if status is None:
            return self.async_show_form(
                step_id="reconfigure_pair",
                errors={"base": error or "unknown"},
                description_placeholders=placeholders,
            )
        if status.host_id != self._host_id:
            return self.async_abort(reason="wrong_device")
        return await self.async_step_account()

    # --- options ---------------------------------------------------------------------------

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> Ps5OptionsFlow:
        return Ps5OptionsFlow()


class Ps5OptionsFlow(OptionsFlowWithReload):
    """Polling interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])}
            )
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=1,
                            unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
        )
