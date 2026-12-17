"""Shared fixtures for integration tests. All data is fictitious."""

from __future__ import annotations

import sys
import types
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ps5_local.const import CONF_HOST_ID, CONF_REGISTRATION, DOMAIN
from custom_components.ps5_local.ps5local import HostState, HostStatus, Registration

HOST = "192.0.2.50"  # documentation address (RFC 5737)
HOST_ID = "AABBCCDDEEFF"
REGISTRATION = {
    "regist_key": "3132333435363738",
    "rp_key": "ab" * 16,
    "mac": "aa:bb:cc:dd:ee:ff",
    "nickname": "TEST-PS5",
}
ACCOUNT_ID = "1234567890123456789"


def status(state: HostState = HostState.ON, **kw: Any) -> HostStatus:
    base: dict[str, Any] = {
        "host_id": HOST_ID,
        "host_name": "TEST-PS5",
        "host_type": "PS5",
        "system_version": "13000001",
        "protocol_version": "00030010",
    }
    if state is HostState.OFF:
        return HostStatus.off()
    return HostStatus(state=state, **{**base, **kw})


class FakeClient:
    """Stands in for ps5local.Ps5Client."""

    def __init__(self, host: str, registration: Registration | None = None, **_: Any) -> None:
        self.host = host
        self.registration = registration
        self.kwargs: dict[str, Any] = {}
        self.host_id: str | None = HOST_ID  # what the device at the address reports
        self.state = HostState.ON
        self.system_version = "13000001"
        self.status_error: Exception | None = None
        self.command_error: Exception | None = None
        self.calls: list[str] = []

    async def async_status(self) -> HostStatus:
        if self.status_error:
            raise self.status_error
        return status(self.state, system_version=self.system_version, host_id=self.host_id)

    async def async_wake(self, **_: Any) -> HostStatus:
        self.calls.append("wake")
        if self.command_error:
            raise self.command_error
        if self.state is not HostState.ON:
            self.state = HostState.ON
        return status(self.state)

    async def async_standby(self, **_: Any) -> HostStatus:
        self.calls.append("standby")
        if self.command_error:
            raise self.command_error
        if self.state is HostState.ON:
            self.state = HostState.STANDBY
        return status(self.state)


async def fake_setup(hass: HomeAssistant, entry: Any) -> bool:
    """Stand-in for ``async_setup_entry`` in flow tests: leaves what the real unload reads."""
    entry.runtime_data = SimpleNamespace(platforms=[])
    return True


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let the test Home Assistant load custom_components/ps5_local."""


@pytest.fixture
def client() -> Iterator[FakeClient]:
    fake = FakeClient(HOST)

    def factory(host: str, registration: Registration | None = None, **kwargs: Any) -> FakeClient:
        # Record what the integration hands to the client, so tests can check it.
        fake.host, fake.registration, fake.kwargs = host, registration, kwargs
        return fake

    with patch("custom_components.ps5_local.Ps5Client", side_effect=factory):
        yield fake


@pytest.fixture
def entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="TEST-PS5",
        unique_id=HOST_ID,
        data={CONF_HOST: HOST, CONF_HOST_ID: HOST_ID, CONF_REGISTRATION: dict(REGISTRATION)},
    )


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, entry: MockConfigEntry, client: FakeClient
) -> Callable[[], Any]:
    async def _setup() -> MockConfigEntry:
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _setup


@pytest.fixture
def fake_psn_integration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand-in for the official PSN integration, so HA can unload its (fake) entries."""
    stub = types.ModuleType("homeassistant.components.playstation_network")

    async def async_setup_entry(hass: HomeAssistant, entry: Any) -> bool:
        return True

    async def async_unload_entry(hass: HomeAssistant, entry: Any) -> bool:
        return True

    stub.async_setup_entry = async_setup_entry  # type: ignore[attr-defined]
    stub.async_unload_entry = async_unload_entry  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "homeassistant.components.playstation_network", stub)
