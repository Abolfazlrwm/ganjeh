"""Envelope encryption and blind indexing.

* Every user gets a random 256-bit data key (DEK). The DEK is stored only
  wrapped (AES-256-GCM) by the deployment's master key, so a database dump
  alone cannot decrypt the content fields. Deleting the user row removes the
  live wrapped key; earlier backups can retain a restorable copy.
* Content fields are AES-256-GCM encrypted with the DEK. The associated data
  binds each ciphertext to its user and field name, so ciphertexts cannot be
  swapped between users or columns without failing authentication.
* Search terms are stored as keyed 64-bit HMACs ("blind index") derived from
  the DEK, so the server can run BM25 without storing readable words.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
from typing import Final

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FORMAT_VERSION: Final = 1
_NONCE: Final = 12


class DecryptionError(Exception):
    """Ciphertext is corrupt, tampered with, or belongs to another key/field."""


def generate_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def encode_key(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode()


def decode_master_key(value: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode(value.strip().encode())
    except (binascii.Error, ValueError) as exc:
        raise ValueError("master key must be urlsafe base64") from exc
    if len(key) != 32:
        raise ValueError("master key must decode to exactly 32 bytes")
    return key


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(_NONCE)
    return bytes([FORMAT_VERSION]) + nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < 1 + _NONCE + 16 or blob[0] != FORMAT_VERSION:
        raise DecryptionError("unknown ciphertext format")
    nonce, body = blob[1 : 1 + _NONCE], blob[1 + _NONCE :]
    try:
        return AESGCM(key).decrypt(nonce, body, aad)
    except Exception as exc:  # cryptography raises InvalidTag
        raise DecryptionError("authentication failed") from exc


class MasterKey:
    """Wraps and unwraps per-user data keys."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("master key must be 32 bytes")
        self._key = key

    def wrap(self, dek: bytes, user_id: int) -> bytes:
        return _seal(self._key, dek, f"dek:{user_id}".encode())

    def unwrap(self, blob: bytes, user_id: int) -> bytes:
        return _open(self._key, blob, f"dek:{user_id}".encode())

    def new_user_cipher(self, user_id: int) -> tuple[UserCipher, bytes]:
        """A fresh DEK for ``user_id``: the cipher and the wrapped blob to store."""
        dek = generate_key()
        return UserCipher(dek, user_id), self.wrap(dek, user_id)

    def user_cipher(self, wrapped: bytes, user_id: int) -> UserCipher:
        return UserCipher(self.unwrap(wrapped, user_id), user_id)

    def __repr__(self) -> str:
        return "MasterKey(<redacted>)"


class UserCipher:
    """All cryptographic operations on one user's data."""

    def __init__(self, dek: bytes, user_id: int) -> None:
        self.user_id = user_id
        self._dek = dek
        self._index_key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=b"ganjeh/blind-index/v1"
        ).derive(dek)

    def _aad(self, field: str) -> bytes:
        return f"{self.user_id}:{field}".encode()

    def encrypt(self, value: str, field: str) -> bytes:
        return _seal(self._dek, value.encode("utf-8"), self._aad(field))

    def decrypt(self, blob: bytes, field: str) -> str:
        return _open(self._dek, blob, self._aad(field)).decode("utf-8")

    def encrypt_optional(self, value: str | None, field: str) -> bytes | None:
        return None if value is None else self.encrypt(value, field)

    def decrypt_optional(self, blob: bytes | None, field: str) -> str | None:
        return None if blob is None else self.decrypt(blob, field)

    def term_hash(self, term: str) -> int:
        """Keyed 64-bit blind-index value for a search term (signed, fits BIGINT)."""
        digest = hmac.new(self._index_key, term.encode("utf-8"), hashlib.sha256).digest()
        return int.from_bytes(digest[:8], "big", signed=True)

    def __repr__(self) -> str:
        return f"UserCipher(user_id={self.user_id}, key=<redacted>)"
