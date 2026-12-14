"""Tests for PSN account discovery (fake config entries; fictitious IDs)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import pytest

from custom_components.ps5_local.psn_account import (
    PSN_DOMAIN,
    PsnAccount,
    find_psn_accounts,
    normalize_account_id,
)


class State(StrEnum):  # mirrors homeassistant.config_entries.ConfigEntryState values
    LOADED = "loaded"
    SETUP_RETRY = "setup_retry"
    SETUP_ERROR = "setup_error"
    NOT_LOADED = "not_loaded"


@dataclass
class FakeEntry:
    unique_id: str | None
    title: str = "FakeOnlineId"
    domain: str = PSN_DOMAIN
    state: State = State.LOADED
    disabled_by: str | None = None

    @property
    def data(self) -> dict:  # must never be read by the code under test
        raise AssertionError("entry.data (NPSSO) must not be read")


def test_loaded_entry_gives_account() -> None:
    accounts = find_psn_accounts([FakeEntry("1234567890123456789")])
    assert accounts == [PsnAccount("FakeOnlineId", "1234567890123456789")]


def test_no_entries_means_ask_the_user() -> None:
    assert find_psn_accounts([]) == []


@pytest.mark.parametrize(
    "entry",
    [
        FakeEntry("123", state=State.SETUP_RETRY),
        FakeEntry("123", state=State.SETUP_ERROR),
        FakeEntry("123", state=State.NOT_LOADED),
        FakeEntry("123", disabled_by="user"),
        FakeEntry("123", domain="ps4"),
        FakeEntry(None),
        FakeEntry("not-a-number"),
        FakeEntry("0"),
        FakeEntry(str(2**64)),
        FakeEntry("-5"),
        FakeEntry("١٢٣"),  # non-ASCII digits are not valid IDs
    ],
)
def test_unusable_entries_are_ignored(entry: FakeEntry) -> None:
    assert find_psn_accounts([entry]) == []


def test_several_accounts_and_duplicates() -> None:
    accounts = find_psn_accounts(
        [FakeEntry("111", title="A"), FakeEntry("222", title="B"), FakeEntry("111", title="A2")]
    )
    assert [a.account_id for a in accounts] == ["111", "222"]
    assert accounts[0].title == "A"


def test_blank_title_gets_a_default() -> None:
    assert find_psn_accounts([FakeEntry("5", title="")])[0].title == "PlayStation Network"


def test_state_accepts_plain_string() -> None:
    entry = FakeEntry("7")
    entry.state = "loaded"  # type: ignore[assignment]
    assert len(find_psn_accounts([entry])) == 1


def test_normalize_account_id() -> None:
    assert normalize_account_id(" 0042 ") == "42"
    assert normalize_account_id(42) == "42"
    for bad in (None, "", "4 2", "4.2", "abc", 0, -1, 2**64):
        assert normalize_account_id(bad) is None


def test_repr_hides_the_id() -> None:
    assert "123456" not in repr(PsnAccount("X", "123456"))
