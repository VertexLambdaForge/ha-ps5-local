"""The key tables are exactly playactor's PS5 tables (see scripts/gen_keys.py)."""

from __future__ import annotations

import hashlib

import pytest

from ps5local import _keys

# SHA-256 of the PS5 tables in playactor src/remoteplay/crypto/keys.ts at commit
# 435482d36c96bc73996caa580e99d804a48de25f.
EXPECTED = {
    "INIT_KEYS": ("53b11608360076562655967ca89d6bd5e9b8c05220644075bb49876c95cd3965", 512),
    "AERO_KEYS": ("3299d292a30e9be23c16a79bdd1a7cf8862a973ead751fd20d6d7c48154edeb0", 512),
    "AUTH_NONCE_KEYS": ("1db53dc52e9259b87d3b4e6c93ed008eb3aeed3a05d8dbeb27ce12c92511beb9", 3584),
    "AUTH_SEED_KEYS": ("22f6776ae81cc9bf2e562abee4618e3a32557875af5cd346145a5f2a5d81009b", 3584),
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_table_is_unchanged(name: str) -> None:
    digest, size = EXPECTED[name]
    table = getattr(_keys, name)
    assert len(table) == size
    assert hashlib.sha256(table).hexdigest() == digest
