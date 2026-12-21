# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
from imperal_sdk.auth.client import ImperalAuth, AuthError
from imperal_sdk.auth.refresh import (
    DEFAULT_TERMINAL_REFRESH_CODE,
    REFRESH_REFUSAL_REASON_TO_CODE,
    RETRYABLE_REFRESH_CODE,
    RETRYABLE_REFRESH_CODES,
    TERMINAL_REFRESH_CODES,
    classify_refresh_refusal,
    is_retryable_refresh_response,
    is_terminal_refresh_response,
)
from imperal_sdk.auth.pop import (
    ALG_ES256,
    ALG_HYBRID,
    KEM_ALG_HYBRID,
    KEM_ALG_X25519,
    POP_HEADER,
    POP_PROTOCOL,
    async_pop_request_hook,
    auth_headers,
    bearer_headers,
    build_pop_header_value,
    canonical_pop_message,
    encapsulate_kem_key,
    fetch_kem_binding,
    get_device_id,
    load_or_create_identity,
    pop_headers,
    pq_kem_available,
    pq_sig_available,
    sign_httpx_request,
)

# Note: User/Tenant relocated to imperal_sdk.types.identity in v3.0.0 (W1).
__all__ = [
    "ImperalAuth",
    "AuthError",
    # Refresh refusal taxonomy (single owner for gateway + clients)
    "RETRYABLE_REFRESH_CODE",
    "RETRYABLE_REFRESH_CODES",
    "REFRESH_REFUSAL_REASON_TO_CODE",
    "DEFAULT_TERMINAL_REFRESH_CODE",
    "TERMINAL_REFRESH_CODES",
    "classify_refresh_refusal",
    "is_retryable_refresh_response",
    "is_terminal_refresh_response",
    # Zero-Trust PoP (X-Imperal-Proof) & Hybrid PQ KEM
    "POP_HEADER",
    "POP_PROTOCOL",
    "ALG_ES256",
    "ALG_HYBRID",
    "KEM_ALG_HYBRID",
    "KEM_ALG_X25519",
    "pq_sig_available",
    "pq_kem_available",
    "load_or_create_identity",
    "get_device_id",
    "canonical_pop_message",
    "build_pop_header_value",
    "pop_headers",
    "bearer_headers",
    "auth_headers",
    "sign_httpx_request",
    "async_pop_request_hook",
    "encapsulate_kem_key",
    "fetch_kem_binding",
]
