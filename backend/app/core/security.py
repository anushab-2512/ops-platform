"""Device API key generation and hashing helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from collections.abc import Mapping


KEY_PREFIX = "ops_"


def generate_api_key() -> str:
    """Return a high-entropy random device API key (shown once to the caller)."""
    return f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"


def derive_device_api_key(seed: str, device_id: str) -> str:
    """Derive a stable per-device API key from a master secret seed (HMAC-SHA256).

    Used only when ``DEVICE_KEY_SEED`` is explicitly configured (e.g. ephemeral
    cloud containers) so restarts never break seeded device authentication.
    """
    digest = hmac.new(
        seed.encode("utf-8"),
        f"ops-platform:device-key:{device_id}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    token = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"{KEY_PREFIX}{token}"


def resolve_seed_device_keys(
    device_ids: list[str],
    env: Mapping[str, str] | None = None,
) -> dict[str, str] | None:
    """Resolve optional env-configured keys for seed devices.

    Priority:
      1. ``DEVICE_KEYS_JSON``: JSON object mapping ``device_id -> api_key``.
      2. ``DEVICE_KEY_SEED``: secret seed deriving stable HMAC keys for each ID.
      3. ``None`` when neither is configured (local random key behavior).
    """
    source = os.environ if env is None else env
    raw_json = (source.get("DEVICE_KEYS_JSON") or "").strip()
    if raw_json:
        parsed = json.loads(raw_json)
        if not isinstance(parsed, dict) or not parsed:
            raise ValueError("DEVICE_KEYS_JSON must be a non-empty JSON object.")
        return {str(k): str(v) for k, v in parsed.items()}

    seed = (source.get("DEVICE_KEY_SEED") or "").strip()
    if seed:
        return {dev_id: derive_device_api_key(seed, dev_id) for dev_id in device_ids}

    return None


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
