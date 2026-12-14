"""Find the PSN account ID from the official PlayStation Network integration.

Pairing a PS5 needs the numeric PSN account ID plus the PIN shown on the console. If the
user already has the official ``playstation_network`` integration set up, its config
entry's ``unique_id`` *is* that account ID, so we can skip asking for it.

Privacy rule: this module only reads ``entry.unique_id`` and ``entry.title``. It must
never touch ``entry.data`` (it holds the user's NPSSO token).

It is written against the config-entry attributes only (no Home Assistant import), so it
is unit-testable without a running Home Assistant.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

PSN_DOMAIN = "playstation_network"
_MAX_ACCOUNT_ID = 2**64


@dataclass(frozen=True, slots=True)
class PsnAccount:
    """A PSN account the user already linked in Home Assistant."""

    title: str  # shown in the UI (the PSN online ID, as the official integration titles it)
    account_id: str  # numeric PSN account ID, as a decimal string

    def __repr__(self) -> str:  # keep the ID out of logs
        return f"PsnAccount(title={self.title!r}, account_id=<redacted>)"


def normalize_account_id(value: object) -> str | None:
    """Return a canonical numeric account ID string, or ``None`` if ``value`` is invalid."""
    text = str(value).strip() if value is not None else ""
    if not text.isascii() or not text.isdigit():
        return None
    number = int(text)
    if not 0 < number < _MAX_ACCOUNT_ID:
        return None
    return str(number)


def find_psn_accounts(entries: Iterable[Any]) -> list[PsnAccount]:
    """Return the accounts of active, configured PlayStation Network entries.

    ``entries`` is what ``hass.config_entries.async_entries("playstation_network")`` returns.
    Entries that are disabled, not loaded (still failing or being set up), of another domain,
    or without a valid numeric ``unique_id`` are ignored. Friends tracked by the official
    integration are *subentries* and never appear here, so every result is the user's own
    account.
    """
    found: dict[str, PsnAccount] = {}
    for entry in entries:
        if getattr(entry, "domain", None) != PSN_DOMAIN:
            continue
        if getattr(entry, "disabled_by", None) is not None:
            continue
        state = getattr(entry, "state", None)
        if str(getattr(state, "value", state)) != "loaded":
            continue
        account_id = normalize_account_id(getattr(entry, "unique_id", None))
        if account_id is None:
            continue
        title = str(getattr(entry, "title", "") or "PlayStation Network")
        found.setdefault(account_id, PsnAccount(title=title, account_id=account_id))
    return list(found.values())
