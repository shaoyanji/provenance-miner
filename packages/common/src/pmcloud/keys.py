"""API key generation and hashing.

Keys are ``pm_live_`` plus 32 random bytes, urlsafe-encoded. Only the sha256 of
the full key is stored; the plaintext exists in exactly one HTTP response.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

KEY_PREFIX = "pm_live_"
DISPLAY_PREFIX_LENGTH = 8
ALL_SCOPES = ("mine", "read", "keys", "billing")
DEFAULT_SCOPES = ("mine", "read")


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def display_prefix(key: str) -> str:
    """The first 8 characters of the random part, safe to show in a key list."""
    return key[len(KEY_PREFIX) : len(KEY_PREFIX) + DISPLAY_PREFIX_LENGTH]


def hashes_match(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
