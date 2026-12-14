"""Crypto tests against playactor/chiaki vectors (fictitious data only)."""

from __future__ import annotations

import pytest

from ps5local import crypto, ddp
from ps5local.models import Registration
from ps5local.register import account_id_to_base64, build_payload, parse_record

from . import vectors


def test_pin_seed_ps5() -> None:
    assert crypto.generate_pin_seed(78703893, 0x1E) == bytes(
        [
            0xE2,
            0x9D,
            0x64,
            0x4C,
            0x14,
            0x1B,
            0x9D,
            0x61,
            0x74,
            0x31,
            0xA5,
            0x6D,
            0x34,
            0xCF,
            0xC1,
            0x7F,
        ]
    )


def test_iv_ps5() -> None:
    nonce = bytes(
        [
            0x3E,
            0x7E,
            0x7A,
            0x82,
            0x59,
            0x73,
            0xAD,
            0xAB,
            0x2F,
            0x69,
            0x43,
            0x46,
            0xBD,
            0x44,
            0xDA,
            0xB5,
        ]
    )
    assert crypto.generate_iv(nonce, 0) == bytes(
        [
            0x90,
            0x44,
            0x40,
            0x82,
            0x73,
            0xF8,
            0x04,
            0x4D,
            0xCA,
            0x76,
            0x7B,
            0x5A,
            0x16,
            0x39,
            0x4D,
            0x64,
        ]
    )


def test_registration_payload_matches_reference_vector() -> None:
    body, _ = build_payload(vectors.PIN, vectors.ACCOUNT_ID_B64, vectors.NONCE)
    assert body.hex() == vectors.PAYLOAD_HEX


def test_registration_codec_roundtrip_is_symmetric() -> None:
    codec_a, _ = crypto.create_registration_codec(12345678, vectors.NONCE)
    codec_b, _ = crypto.create_registration_codec(12345678, vectors.NONCE)
    assert codec_b.decrypt(codec_a.encrypt(b"hello remote play")) == b"hello remote play"


def test_session_crypto_counters_advance() -> None:
    sc = crypto.SessionCrypto(bytes(range(16)), bytes(range(16, 32)))
    first = sc.encrypt(b"x" * 16)
    second = sc.encrypt(b"x" * 16)
    assert first != second  # new IV per call
    other = crypto.SessionCrypto(bytes(range(16)), bytes(range(16, 32)))
    assert other.decrypt(first) == b"x" * 16
    assert other.decrypt(second) == b"x" * 16


def test_session_crypto_rejects_bad_sizes() -> None:
    with pytest.raises(ValueError):
        crypto.SessionCrypto(b"short", bytes(16))


def test_account_id_encoding() -> None:
    # numeric IDs are 8 little-endian bytes (the reference vector's bytes are synthetic)
    assert account_id_to_base64(66) == "QgAAAAAAAAA="
    assert account_id_to_base64("66") == "QgAAAAAAAAA="
    assert account_id_to_base64(vectors.ACCOUNT_ID_B64) == vectors.ACCOUNT_ID_B64
    for bad in (0, -1, 2**64, "abc", ""):
        with pytest.raises(ValueError):
            account_id_to_base64(bad)


def test_parse_record() -> None:
    raw = b"PS5-RegistKey:abcd\r\nRP-Key:00ff\r\nPS5-Nickname:TEST\r\n"
    assert parse_record(raw) == {"PS5-RegistKey": "abcd", "RP-Key": "00ff", "PS5-Nickname": "TEST"}


def test_wake_credential_double_decode() -> None:
    inner = "00000000000000ff"  # what the console really means
    header = inner.encode().hex() + "0000"  # hex of ASCII hex, zero padded
    assert ddp.format_credential(header) == "255"
    with pytest.raises(ValueError):
        ddp.format_credential("zz")


def test_registration_repr_is_redacted() -> None:
    reg = Registration(regist_key="aa", rp_key="bb" * 16, nickname="TEST")
    assert "aa" not in repr(reg) and "bb" not in repr(reg)
    assert Registration.from_dict(reg.to_dict()) == reg
