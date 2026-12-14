"""The integration with the REAL Ps5Client talking DDP to a simulated console over loopback."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ps5_local.const import CONF_HOST_ID, CONF_REGISTRATION, DOMAIN
from custom_components.ps5_local.ps5local import Ps5Client, Registration

from .conftest import HOST_ID, REGISTRATION

RESP = (
    "HTTP/1.1 {code}\nhost-id:AABBCCDDEEFF\nhost-type:PS5\nhost-name:TEST-PS5\n"
    "host-request-port:997\ndevice-discovery-protocol-version:00030010\n"
    "system-version:13000001\n"
)


class FakeDdpConsole(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.code: str | None = "200 Ok"  # None -> does not answer (console off)
        self.transport: asyncio.DatagramTransport | None = None
        self.queries = 0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if data.startswith(b"SRCH") and self.transport and self.code:
            self.queries += 1
            self.transport.sendto(RESP.format(code=self.code).encode(), addr)


@pytest.mark.usefixtures("socket_enabled")
async def test_state_comes_from_real_ddp_polling(hass: HomeAssistant) -> None:
    loop = asyncio.get_running_loop()
    console = FakeDdpConsole()
    transport, _ = await loop.create_datagram_endpoint(lambda: console, local_addr=("127.0.0.1", 0))
    port = transport.get_extra_info("sockname")[1]

    def real_client(host: str, registration: Registration | None = None, **_: Any) -> Ps5Client:
        return Ps5Client(host, registration, ddp_port=port)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="TEST-PS5",
        unique_id=HOST_ID,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_HOST_ID: HOST_ID,
            CONF_REGISTRATION: dict(REGISTRATION),
        },
    )
    entry.add_to_hass(hass)
    try:
        with patch("custom_components.ps5_local.Ps5Client", side_effect=real_client):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            coordinator = entry.runtime_data

            assert hass.states.get("media_player.test_ps5").state == "on"
            assert hass.states.get("sensor.test_ps5_power_state").state == "on"

            console.code = "620 Server Standby"
            await coordinator.async_refresh()
            assert hass.states.get("media_player.test_ps5").state == "off"
            assert hass.states.get("sensor.test_ps5_power_state").state == "standby"

            console.code = None  # unplugged: no answer, no error
            await coordinator.async_refresh()
            assert coordinator.last_update_success
            # silence right after a known state is held (the console is also silent while
            # it changes power state); past the grace window it becomes `off`
            assert hass.states.get("sensor.test_ps5_power_state").state == "standby"
            now = coordinator._now()
            coordinator._now = lambda: now + coordinator.off_grace + 1
            await coordinator.async_refresh()
            assert hass.states.get("sensor.test_ps5_power_state").state == "off"
            assert console.queries >= 2
            await hass.config_entries.async_unload(entry.entry_id)
    finally:
        transport.close()
