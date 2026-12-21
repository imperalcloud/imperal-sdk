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
from typing import Any

RETRYABLE_REFRESH_CODE = "refresh_in_progress"
RETRYABLE_REFRESH_CODES: frozenset[str] = frozenset({RETRYABLE_REFRESH_CODE})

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


def _extract_code(payload: dict[str, Any]) -> str:
    for key in ("code", "error", "reason"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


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
        if payload.get("retryable") is True or payload.get("terminal") is False:
            return True
        if _extract_code(payload) in RETRYABLE_REFRESH_CODES:
            return True
    if payload is not None and payload.get("retryable") is True and payload.get("terminal") is False:
        return True
    return False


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
    if payload.get("terminal") is False or payload.get("retryable") is True:
        return False
    if payload.get("terminal") is True:
        return True
    code = _extract_code(payload)
    return code in TERMINAL_REFRESH_CODES or code in REFRESH_REFUSAL_REASON_TO_CODE
