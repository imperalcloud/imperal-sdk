"""Signed OAuth ``state`` builder & verifier — canonical single source of truth
shared between the SDK (kernel) and Auth Gateway (``app/oauth/state.py``).

Format: ``{payload_b64url}.{sig_b64url}`` where
``sig = HMAC-SHA256(key, payload_b64url)``.

Security invariants (P0-5):
- Every signed ``state`` carries ``iat``, ``exp`` (default TTL 600s) and a
  128-bit cryptographic ``nonce`` to prevent indefinite OAuth CSRF replay and
  account-linking attacks.
- Backward-compatible payload shape: still carries ``app_id``, ``user_id``,
  ``tenant_id``, ``provider`` so an older gateway ``verify_state`` accepts it
  immediately before gateway cutover to :func:`verify_oauth_state`.
- No hardcoded fallback secret: ``IMPERAL_OAUTH_STATE_SECRET`` must be set
  explicitly to the same value on kernel and gateway.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Callable

DEFAULT_OAUTH_STATE_TTL_SECONDS = 600


class BadOAuthState(ValueError):
    """Raised when an OAuth ``state`` token is malformed, forged, expired or replayed."""


# Alias matching gateway's historical ``app.oauth.state.BadState``.
BadState = BadOAuthState


def _key() -> bytes:
    # No constant/public fallback: this package is published, so a hardcoded
    # key would be world-readable and let anyone forge `state` (OAuth CSRF /
    # account-takeover). Require an explicitly configured secret, identical on
    # the kernel (where this signs) and the gateway (where it verifies).
    key = os.getenv("IMPERAL_OAUTH_STATE_SECRET")
    if not key:
        raise RuntimeError(
            "IMPERAL_OAUTH_STATE_SECRET must be set (same value on the kernel and "
            "the gateway) to sign OAuth state — refusing an insecure fallback."
        )
    return key.encode()


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(payload: str) -> str:
    return _b64e(hmac.new(_key(), payload.encode(), hashlib.sha256).digest())


def build_oauth_state(
    app_id: str,
    user_id: str,
    tenant_id: str,
    provider: str,
    *,
    ttl_seconds: int = DEFAULT_OAUTH_STATE_TTL_SECONDS,
) -> str:
    """Build a short-lived, nonce-bound HMAC-SHA256 OAuth ``state`` token."""
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be a positive integer")
    now = int(time.time())
    payload = _b64e(
        json.dumps(
            {
                "app_id": app_id,
                "user_id": user_id,
                "tenant_id": tenant_id,
                "provider": provider,
                "iat": now,
                "exp": now + ttl_seconds,
                "nonce": secrets.token_urlsafe(16),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    return f"{payload}.{_sign(payload)}"


def verify_oauth_state(
    state: str,
    *,
    require_exp: bool = True,
    now: int | None = None,
    consume_nonce: Callable[[str, int], bool] | None = None,
) -> dict[str, Any]:
    """Verify HMAC signature, required claims, expiry and optional single-use nonce.

    Args:
        state: Token produced by :func:`build_oauth_state`.
        require_exp: When True (default), rejects legacy tokens missing
            ``iat``/``exp``/``nonce``. Pass ``False`` only during a temporary
            rollout window if legacy in-flight tokens must still be accepted.
        now: Optional unix timestamp override for deterministic tests.
        consume_nonce: Optional callback ``(nonce, remaining_ttl_s) -> bool``
            returning True on first use and False on replay (e.g. Redis SETNX).
    """
    if not isinstance(state, str) or "." not in state:
        raise BadOAuthState("malformed state")
    try:
        payload, sig = state.split(".", 1)
        if not hmac.compare_digest(sig, _sign(payload)):
            raise BadOAuthState("signature mismatch")
        data = json.loads(_b64d(payload))
    except BadOAuthState:
        raise
    except Exception as exc:
        raise BadOAuthState(f"malformed state: {exc}") from exc

    if not isinstance(data, dict):
        raise BadOAuthState("invalid state payload")
    for required in ("app_id", "user_id", "tenant_id", "provider"):
        if not data.get(required):
            raise BadOAuthState(f"missing field: {required}")

    current = int(time.time()) if now is None else int(now)
    has_exp = "exp" in data
    has_iat = "iat" in data
    has_nonce = bool(data.get("nonce"))

    if require_exp and not (has_exp and has_iat and has_nonce):
        raise BadOAuthState("missing required iat/exp/nonce claims")

    if has_exp:
        try:
            exp = int(data["exp"])
        except (TypeError, ValueError) as exc:
            raise BadOAuthState("invalid exp claim") from exc
        if exp <= current:
            raise BadOAuthState("state expired")
        remaining_ttl = max(1, exp - current)
    else:
        remaining_ttl = DEFAULT_OAUTH_STATE_TTL_SECONDS

    if has_iat:
        try:
            iat = int(data["iat"])
        except (TypeError, ValueError) as exc:
            raise BadOAuthState("invalid iat claim") from exc
        if iat > current + 60:
            raise BadOAuthState("state issued in the future")

    if consume_nonce is not None:
        nonce = data.get("nonce")
        if not isinstance(nonce, str) or not nonce:
            raise BadOAuthState("missing nonce")
        if not consume_nonce(nonce, remaining_ttl):
            raise BadOAuthState("state replayed")

    return data
