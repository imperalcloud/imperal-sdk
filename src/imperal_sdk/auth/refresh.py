# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Canonical refresh-token refusal taxonomy shared by gateway and every Imperal client.

Single source of truth for classifying ``POST /v1/auth/refresh`` refusals across
Auth Gateway, Python clients (``imperal-mcp``, ``webbee``), Desktop (Rust/Tauri),
and Mobile (iOS/watchOS):

- ``claim_race_lost`` -> HTTP 409 ``refresh_in_progress`` (``terminal=False``, ``retryable=True``).
  Clients must retry with jitter and NEVER log the user out.
- Known terminal refusal reasons -> HTTP 401 with structured ``code``, ``error``,
  ``reason``, and ``terminal=True``.
- Transport errors, 5xx, 403 WAF challenges, or unstructured responses are NEVER
  terminal logout verdicts.
"""
from __future__ import annotations

import json
import secrets
from typing import Any

RETRYABLE_REFRESH_CODE = "refresh_in_progress"
RETRYABLE_REFRESH_CODES: frozenset[str] = frozenset({RETRYABLE_REFRESH_CODE, "claim_race_lost"})

REFRESH_REFUSAL_REASON_TO_CODE: dict[str, str] = {
    "token_revoked": "token_revoked",
    "session_revoked": "session_revoked",
    "rotated_reuse_detected": "rotated_reuse_detected",
    "rotated_beyond_grace": "rotated_reuse_detected",
    "reuse_detected": "rotated_reuse_detected",
    "refresh_token_reused": "refresh_token_reused",
    "token_expired": "refresh_token_expired",
    "refresh_token_expired": "refresh_token_expired",
    "user_inactive": "user_inactive",
    "account_disabled": "account_disabled",
    "session_not_found": "session_not_found",
}

DEFAULT_TERMINAL_REFRESH_CODE = "invalid_refresh_token"

TERMINAL_REFRESH_CODES: frozenset[str] = frozenset(
    set(REFRESH_REFUSAL_REASON_TO_CODE.values()) | {DEFAULT_TERMINAL_REFRESH_CODE}
)

_EXTRA_TERMINAL_CODES: frozenset[str] = frozenset(
    {"invalid_grant", "revoked", "refresh_token_invalid"}
)

MAX_REFRESH_CONFLICT_RETRIES = 3


class AuthRefreshError(RuntimeError):
    """Base error for ``POST /v1/auth/refresh`` failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "",
        retryable: bool = False,
        is_conflict: bool = False,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable
        self.is_conflict = is_conflict
        self.retry_after_s = retry_after_s


class TerminalAuthError(AuthRefreshError):
    """Confirmed terminal session rejection (revoked/expired/missing session).

    Callers must treat this as logged-out and stop retrying the refused token.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = 401,
        code: str = DEFAULT_TERMINAL_REFRESH_CODE,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            code=code,
            retryable=False,
            is_conflict=False,
        )


class TransientAuthError(AuthRefreshError):
    """Non-verdict / temporary failure (network, 5xx, 429, 409 conflict, proxy 401).

    Callers must retry and NEVER treat this as logged-out.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "",
        is_conflict: bool = False,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            code=code,
            retryable=True,
            is_conflict=is_conflict,
            retry_after_s=retry_after_s,
        )


def classify_refresh_refusal(reason: str | None) -> tuple[int, dict[str, Any]]:
    """Map an internal refresh refusal reason to its canonical HTTP status and JSON body.

    Matches gateway ``app/auth/router.py::_classify_refresh_refusal`` 1:1.
    """
    raw = (reason or "unknown").strip().lower()
    if raw == "claim_race_lost":
        return 409, {
            "detail": "Concurrent token refresh in progress; retry",
            "code": RETRYABLE_REFRESH_CODE,
            "error": RETRYABLE_REFRESH_CODE,
            "reason": raw,
            "terminal": False,
            "retryable": True,
        }
    code = REFRESH_REFUSAL_REASON_TO_CODE.get(raw, DEFAULT_TERMINAL_REFRESH_CODE)
    return 401, {
        "detail": "Invalid or expired refresh token",
        "code": code,
        "error": code,
        "reason": raw,
        "terminal": True,
    }


def _parse_body(body: dict[str, Any] | str | bytes | None) -> dict[str, Any] | None:
    if isinstance(body, dict):
        return body
    if isinstance(body, (bytes, bytearray)):
        try:
            body = body.decode("utf-8", "replace")
        except Exception:
            return None
    if isinstance(body, str):
        raw = body.strip()
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _extract_bool(payload: dict[str, Any], key: str) -> bool | None:
    val = payload.get(key)
    if isinstance(val, bool):
        return val
    detail = payload.get("detail")
    if isinstance(detail, dict):
        nested = detail.get(key)
        if isinstance(nested, bool):
            return nested
    return None


def _extract_codes(payload: dict[str, Any]) -> list[str]:
    out: list[str] = []
    detail = payload.get("detail")
    candidates = [
        payload.get("code"),
        payload.get("error_code"),
        payload.get("error"),
        payload.get("reason"),
    ]
    if isinstance(detail, dict):
        candidates.extend(
            [
                detail.get("code"),
                detail.get("error_code"),
                detail.get("error"),
                detail.get("reason"),
            ]
        )
    elif isinstance(detail, str):
        candidates.append(detail)
    for val in candidates:
        if isinstance(val, str) and val.strip():
            norm = val.strip().lower()
            if norm not in out:
                out.append(norm)
    return out


def _extract_code(payload: dict[str, Any]) -> str:
    codes = _extract_codes(payload)
    return codes[0] if codes else ""


def is_retryable_refresh_response(
    status_code: int,
    body: dict[str, Any] | str | bytes | None = None,
) -> bool:
    """Return True if a ``/v1/auth/refresh`` failure is transient / retryable (never logout)."""
    if status_code in (408, 425, 429) or status_code >= 500:
        return True
    payload = _parse_body(body)
    if status_code == 409:
        if payload is None:
            return True
        if _extract_bool(payload, "retryable") is True or _extract_bool(payload, "terminal") is False:
            return True
        if any(c in RETRYABLE_REFRESH_CODES for c in _extract_codes(payload)):
            return True
    if payload is not None and _extract_bool(payload, "retryable") is True and _extract_bool(payload, "terminal") is False:
        return True
    return False


def is_refresh_conflict_retryable(
    status_code: int,
    body: dict[str, Any] | str | bytes | None = None,
) -> bool:
    """Return True when the gateway signaled a concurrent refresh conflict to retry with jitter."""
    if status_code == 409 and is_retryable_refresh_response(status_code, body):
        return True
    payload = _parse_body(body)
    if payload is None:
        return False
    if _extract_bool(payload, "retryable") is True and _extract_bool(payload, "terminal") is False:
        return True
    if _extract_bool(payload, "terminal") is not True:
        if any(c in RETRYABLE_REFRESH_CODES for c in _extract_codes(payload)):
            return True
    return False


def refresh_conflict_backoff_ms(attempt: int, jitter_seed: int | None = None) -> int:
    """Canonical jittered backoff (ms) for ``409 refresh_in_progress`` conflict retries.

    Matches Desktop/iOS ``refresh_conflict_backoff_ms`` 1:1:
    attempt 0 -> 180..330ms, attempt 1 -> 420..570ms, attempt 2+ -> 850..1000ms.
    """
    base = 180 if attempt <= 0 else (420 if attempt == 1 else 850)
    seed = secrets.randbelow(151) if jitter_seed is None else (abs(int(jitter_seed)) % 151)
    return base + seed


def is_terminal_refresh_response(
    status_code: int,
    body: dict[str, Any] | str | bytes | None = None,
) -> bool:
    """Return True ONLY when the gateway explicitly issued a terminal logout verdict.

    Matches Desktop/iOS ``is_terminal_refresh_response`` semantics:
    - Non-401 responses (e.g. 409 conflict, 403 WAF, 5xx) are NEVER terminal.
    - Explicit ``terminal: false`` or ``retryable: true`` is NEVER terminal.
    - On 401: terminal if ``terminal: true`` or ``code``/``error``/``reason`` is in
      :data:`TERMINAL_REFRESH_CODES` (or maps to one via :data:`REFRESH_REFUSAL_REASON_TO_CODE`).
    - Unknown 401 payloads (e.g. ``{"error": "upstream_timeout"}`` from a proxy) are NOT terminal.
    """
    if status_code != 401:
        return False
    payload = _parse_body(body)
    if payload is None:
        return False
    if _extract_bool(payload, "terminal") is False or _extract_bool(payload, "retryable") is True:
        return False
    if _extract_bool(payload, "terminal") is True:
        return True
    for code in _extract_codes(payload):
        if (
            code in TERMINAL_REFRESH_CODES
            or code in REFRESH_REFUSAL_REASON_TO_CODE
            or code in _EXTRA_TERMINAL_CODES
        ):
            return True
    return False
