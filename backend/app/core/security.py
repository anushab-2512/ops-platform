"""Device API key generation and hashing helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets


KEY_PREFIX = "ops_"


def generate_api_key() -> str:
    """Return a high-entropy random device API key (shown once to the caller)."""
    return f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    """Return the lowercase SHA-256 hex digest of a device API key.

    SHA-256 is appropriate here because device API keys are 256-bit random
    tokens (not human-chosen passwords), allowing fast O(1) indexed lookup
    during high-volume ingestion bursts.
    """
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def verify_api_key(api_key: str, expected_hash: str) -> bool:
    """Constant-time check of a plaintext API key against its stored hash."""
    if not api_key or not expected_hash:
        return False
    return hmac.compare_digest(hash_api_key(api_key), expected_hash)
