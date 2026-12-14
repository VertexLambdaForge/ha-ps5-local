"""Diagnostics with every identifying value and secret redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import entry_mode
from .coordinator import Ps5ConfigEntry

TO_REDACT = {
    "host",
    "host_id",
    "host_name",
    "registration",
    "regist_key",
    "rp_key",
    "mac",
    "nickname",
    "unique_id",
    "title",
    "account_id",
    "npsso",
    "pin",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: Ps5ConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    status = coordinator.data
    return {
        "entry": async_redact_data(
            {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "mode": entry_mode(entry.data),
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            TO_REDACT,
        ),
        "console": {
            "state": status.state.value,
            "host_type": status.host_type,
            "system_version_major": (status.system_version or "")[:2] or None,
            "protocol_version": status.protocol_version,
            "reports_running_app": bool(status.running_app_titleid or status.running_app_name),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "update_interval_s": coordinator.update_interval.total_seconds()
            if coordinator.update_interval
            else None,
        },
    }
