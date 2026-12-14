"""Diagnostics must not leak keys, identifiers or the account."""

from __future__ import annotations

import json

from custom_components.ps5_local.diagnostics import async_get_config_entry_diagnostics

from .conftest import HOST, HOST_ID, REGISTRATION


async def test_diagnostics_redacts_everything_sensitive(hass, setup_entry, client) -> None:
    entry = await setup_entry()
    dump = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    for secret in (
        REGISTRATION["regist_key"],
        REGISTRATION["rp_key"],
        REGISTRATION["mac"],
        REGISTRATION["nickname"],
        HOST,
        HOST_ID,
        "TEST-PS5",
    ):
        assert secret not in dump, f"{secret!r} leaked into diagnostics"
    assert '"state": "on"' in dump and '"system_version_major": "13"' in dump
    assert "13000001" not in dump  # the full firmware version is not published
