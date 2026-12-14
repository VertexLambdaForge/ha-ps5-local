"""Data models for ps5local."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class HostState(StrEnum):
    """Power state as reported by DDP."""

    ON = "on"
    STANDBY = "standby"
    OFF = "off"  # no DDP answer: powered off or unreachable


@dataclass(frozen=True, slots=True)
class HostStatus:
    """Parsed DDP SRCH response."""

    state: HostState
    host_id: str | None = None
    host_name: str | None = None
    host_type: str | None = None
    host_request_port: int | None = None
    system_version: str | None = None
    protocol_version: str | None = None
    running_app_titleid: str | None = None
    running_app_name: str | None = None
    raw: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def off(cls) -> HostStatus:
        """Status used when the console does not answer."""
        return cls(state=HostState.OFF)


@dataclass(frozen=True, slots=True)
class Registration:
    """Credentials returned by the console after registration. Treat as secret."""

    regist_key: str  # ``PS5-RegistKey`` as sent by the console (hex)
    rp_key: str  # ``RP-Key`` (32 hex chars)
    mac: str | None = None
    nickname: str | None = None

    def __repr__(self) -> str:  # never leak keys into logs or tracebacks
        return f"Registration(nickname={self.nickname!r}, keys=<redacted>)"

    def to_dict(self) -> dict[str, str]:
        """Serialize for ``config_entry.data`` (keys are secrets: never log this)."""
        data = {"regist_key": self.regist_key, "rp_key": self.rp_key}
        if self.mac:
            data["mac"] = self.mac
        if self.nickname:
            data["nickname"] = self.nickname
        return data

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> Registration:
        return cls(
            regist_key=data["regist_key"],
            rp_key=data["rp_key"],
            mac=data.get("mac"),
            nickname=data.get("nickname"),
        )


@dataclass(frozen=True, slots=True)
class DiscoveredConsole:
    """A PS5 found by a subnet scan."""

    address: str  # IPv4 address that answered
    status: HostStatus

    @property
    def host_id(self) -> str:
        """Stable console identifier (never empty for a scan result)."""
        return self.status.host_id or ""

    @property
    def host_name(self) -> str | None:
        return self.status.host_name
