"""Remote Play crypto for PS5 (registration and session authentication).

Algorithms and constants follow playactor (https://github.com/dhleong/playactor,
ISC license, Copyright Daniel Leong); key tables live in the generated ``_keys.py``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

try:  # cryptography >= 43 moved CFB to "decrepit"
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover - older cryptography
    from cryptography.hazmat.primitives.ciphers.modes import CFB

from ._keys import AERO_KEYS, AUTH_NONCE_KEYS, AUTH_SEED_KEYS, INIT_KEYS

NONCE_LENGTH = 16
_HEX = re.compile(r"[0-9a-fA-F]+")


def is_hex(value: str) -> bool:
    """True if ``value`` is a non-empty, even-length string of hex digits (no whitespace)."""
    return len(value) % 2 == 0 and _HEX.fullmatch(value) is not None


PREFACE_LENGTH = 480
RP_VERSION = "1.0"  # Remote Play version string for PS5

# HMAC key used to derive the IV (PS5).
_HMAC_KEY = bytes.fromhex("464687b349ca8ce859c5270f5d7a69d6")


def generate_iv(nonce: bytes, counter: int) -> bytes:
    """IV = HMAC-SHA256(key, nonce || counter_be64)[:16]."""
    digest = hmac.new(_HMAC_KEY, nonce + struct.pack(">Q", counter), hashlib.sha256).digest()
    return digest[:NONCE_LENGTH]


def generate_pin_seed(pin: int, init_key_offset: int) -> bytes:
    """AES key for the registration request, derived from the PIN."""
    seed = bytearray(INIT_KEYS[(i * 0x20 + init_key_offset) % len(INIT_KEYS)] for i in range(16))
    seed[0xC] ^= (pin >> 0x18) & 0xFF
    seed[0xD] ^= (pin >> 0x10) & 0xFF
    seed[0xE] ^= (pin >> 0x08) & 0xFF
    seed[0xF] ^= pin & 0xFF
    return bytes(seed)


def generate_aeropause(nonce: bytes, preface_first_byte: int) -> bytes:
    """16 bytes that embed the client nonce inside the request preface."""
    offset = preface_first_byte >> 3
    wurzelbert = -0x2D & 0xFF
    return bytes(
        ((nonce[i] ^ AERO_KEYS[i * 0x20 + offset]) + wurzelbert + i) & 0xFF for i in range(16)
    )


def transform_server_nonce(server_nonce: bytes) -> bytes:
    """Nonce used for the IV of session (auth) codecs."""
    key_offset = (server_nonce[0] >> 3) * 0x70
    return bytes(
        ((server_nonce[i] - 0x2D - i) & 0xFF) ^ AUTH_NONCE_KEYS[key_offset + i] for i in range(16)
    )


def generate_auth_seed(rp_key: bytes, server_nonce: bytes) -> bytes:
    """AES key for session codecs, derived from RP-Key and the server nonce."""
    key_offset = (server_nonce[7] >> 3) * 0x70
    return bytes(
        (((rp_key[i] + 0x18 + i) & 0xFF) ^ server_nonce[i]) ^ AUTH_SEED_KEYS[key_offset + i]
        for i in range(16)
    )


class CfbCodec:
    """AES-128-CFB stream with independent encrypt and decrypt states."""

    def __init__(self, seed: bytes, iv: bytes) -> None:
        cipher = Cipher(algorithms.AES(seed), CFB(iv))
        self._enc = cipher.encryptor()
        self._dec = cipher.decryptor()

    def encrypt(self, data: bytes) -> bytes:
        return self._enc.update(data)

    def decrypt(self, data: bytes) -> bytes:
        return self._dec.update(data)


def create_registration_codec(pin: int, nonce: bytes | None = None) -> tuple[CfbCodec, bytes]:
    """Return ``(codec, preface)`` for a registration request.

    ``preface`` is the 480-byte unencrypted prefix of the request body; the encrypted
    record follows it.
    """
    if nonce is None:
        nonce = os.urandom(NONCE_LENGTH)
    if len(nonce) != NONCE_LENGTH:
        raise ValueError("nonce must be 16 bytes")

    preface = bytearray(b"A" * PREFACE_LENGTH)
    iv = generate_iv(nonce, 0)
    seed = generate_pin_seed(pin, preface[0x18D] & 0x1F)

    aeropause = generate_aeropause(nonce, preface[0])
    preface[0xC7:0xCF] = aeropause[8:16]
    preface[0x191:0x199] = aeropause[0:8]
    return CfbCodec(seed, iv), bytes(preface)


class SessionCrypto:
    """Per-session counters: a fresh CFB codec is used for every encrypted field."""

    def __init__(self, rp_key: bytes, server_nonce: bytes) -> None:
        if len(rp_key) != NONCE_LENGTH or len(server_nonce) != NONCE_LENGTH:
            raise ValueError("RP-Key and server nonce must be 16 bytes")
        self._seed = generate_auth_seed(rp_key, server_nonce)
        self._nonce = transform_server_nonce(server_nonce)
        self._enc_counter = 0
        self._dec_counter = 0

    def encrypt(self, data: bytes) -> bytes:
        codec = CfbCodec(self._seed, generate_iv(self._nonce, self._enc_counter))
        self._enc_counter += 1
        return codec.encrypt(data)

    def decrypt(self, data: bytes) -> bytes:
        codec = CfbCodec(self._seed, generate_iv(self._nonce, self._dec_counter))
        self._dec_counter += 1
        return codec.decrypt(data)
