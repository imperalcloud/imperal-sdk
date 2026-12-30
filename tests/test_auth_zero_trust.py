# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Tests for canonical Zero-Trust auth contracts in imperal_sdk.auth:

- Refresh refusal taxonomy (1:1 parity with gateway & Desktop/iOS clients)
- Proof-of-Possession (X-Imperal-Proof: ES256 / ES256+ML-DSA-65)
- Hybrid Post-Quantum KEM binding (X25519-MLKEM768 / X25519)
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

import httpx
import pytest

respx = pytest.importorskip("respx")
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, x25519
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from imperal_sdk.auth import (
    ALG_ES256,
    ALG_HYBRID,
    DEFAULT_TERMINAL_REFRESH_CODE,
    KEM_ALG_HYBRID,
    KEM_ALG_X25519,
    POP_HEADER,
    POP_PROTOCOL,
    REFRESH_REFUSAL_REASON_TO_CODE,
    RETRYABLE_REFRESH_CODE,
    TERMINAL_REFRESH_CODES,
    async_pop_request_hook,
    auth_headers,
    bearer_headers,
    build_pop_header_value,
    canonical_pop_message,
    classify_refresh_refusal,
    encapsulate_kem_key,
    fetch_kem_binding,
    get_device_id,
    is_retryable_refresh_response,
    is_terminal_refresh_response,
    load_or_create_identity,
    pop_headers,
    pq_kem_available,
    pq_sig_available,
    sign_httpx_request,
)
from imperal_sdk.auth import pop as pop_mod


def _decode_b64url_json(val: str) -> dict:
    pad = "=" * (-len(val) % 4)
    return json.loads(base64.urlsafe_b64decode(val + pad))


@pytest.fixture(autouse=True)
def _isolated_pop_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    pop_mod.reset_caches_for_tests()
    yield
    pop_mod.reset_caches_for_tests()


# ── Refresh refusal taxonomy ─────────────────────────────────────────────────


def test_classify_claim_race_lost_is_retryable_409():
    status, body = classify_refresh_refusal("claim_race_lost")
    assert status == 409
    assert body["code"] == RETRYABLE_REFRESH_CODE == "refresh_in_progress"
    assert body["error"] == "refresh_in_progress"
    assert body["reason"] == "claim_race_lost"
    assert body["terminal"] is False
    assert body["retryable"] is True
    assert is_retryable_refresh_response(status, body) is True
    assert is_terminal_refresh_response(status, body) is False


@pytest.mark.parametrize(
    "reason,expected_code",
    [
        ("token_revoked", "token_revoked"),
        ("session_revoked", "session_revoked"),
        ("rotated_reuse_detected", "rotated_reuse_detected"),
        ("rotated_beyond_grace", "rotated_reuse_detected"),
        ("reuse_detected", "rotated_reuse_detected"),
        ("refresh_token_reused", "refresh_token_reused"),
        ("token_expired", "refresh_token_expired"),
        ("refresh_token_expired", "refresh_token_expired"),
        ("user_inactive", "user_inactive"),
        ("account_disabled", "account_disabled"),
        ("session_not_found", "session_not_found"),
        ("unknown_weird_reason", DEFAULT_TERMINAL_REFRESH_CODE),
        (None, DEFAULT_TERMINAL_REFRESH_CODE),
    ],
)
def test_classify_terminal_reasons_parity(reason, expected_code):
    status, body = classify_refresh_refusal(reason)
    assert status == 401
    assert body["code"] == expected_code
    assert body["error"] == expected_code
    assert body["terminal"] is True
    assert expected_code in TERMINAL_REFRESH_CODES
    assert is_terminal_refresh_response(status, body) is True
    assert is_terminal_refresh_response(status, json.dumps(body)) is True
    assert is_retryable_refresh_response(status, body) is False


def test_non_terminal_and_transient_responses_never_logout():
    # 5xx, 408, 429, 409 are retryable, never terminal
    for code in (408, 425, 429, 500, 502, 503, 504):
        assert is_retryable_refresh_response(code, "") is True
        assert is_terminal_refresh_response(code, "") is False

    # 403 WAF challenge or unknown proxy 401 must NOT be treated as terminal logout
    assert is_terminal_refresh_response(403, '{"error":"waf_challenge"}') is False
    assert is_terminal_refresh_response(401, '{"error":"upstream_timeout"}') is False
    assert is_terminal_refresh_response(401, "") is False
    assert is_terminal_refresh_response(401, "not json") is False

    # Explicit terminal=False / retryable=True overrides even on 401
    assert (
        is_terminal_refresh_response(
            401, {"code": "token_revoked", "terminal": False, "retryable": True}
        )
        is False
    )
    assert (
        is_retryable_refresh_response(
            401, {"code": "refresh_in_progress", "terminal": False, "retryable": True}
        )
        is True
    )
    assert set(REFRESH_REFUSAL_REASON_TO_CODE.values()).issubset(TERMINAL_REFRESH_CODES)


# ── Zero-Trust Proof-of-Possession (X-Imperal-Proof) ─────────────────────────


def test_pop_header_signature_and_cold_restart_persistence(tmp_path):
    body = b'{"hello":"world"}'
    hdr1 = build_pop_header_value("POST", "/v1/auth/refresh", body)
    p1 = _decode_b64url_json(hdr1)

    assert p1["v"] == 1
    expected_alg = ALG_HYBRID if pq_sig_available() else ALG_ES256
    assert p1["alg"] == expected_alg
    assert p1["device_id"].startswith("cli-")
    assert isinstance(p1["ts"], int)
    assert len(p1["nonce"]) >= 16

    body_hash = hashlib.sha256(body).hexdigest()
    msg = canonical_pop_message(
        "POST", "/v1/auth/refresh", body_hash, p1["ts"], p1["nonce"], p1["device_id"]
    ).encode("utf-8")
    assert msg.startswith(f"{POP_PROTOCOL}\nPOST\n/v1/auth/refresh\n".encode("utf-8"))

    p256_pub = serialization.load_der_public_key(base64.b64decode(p1["p256_pk_b64"]))
    assert isinstance(p256_pub, ec.EllipticCurvePublicKey)
    p256_pub.verify(base64.b64decode(p1["sig_p256_b64"]), msg, ec.ECDSA(hashes.SHA256()))

    if pq_sig_available():
        from dilithium_py.ml_dsa import ML_DSA_65

        assert ML_DSA_65.verify(
            base64.b64decode(p1["mldsa65_pk_b64"]),
            msg,
            base64.b64decode(p1["sig_mldsa65_b64"]),
        )

    # Cold restart: reset memory caches and verify exact key + device_id persistence
    pop_mod.reset_caches_for_tests()
    pop_file = Path(tmp_path) / ".imperal" / "pop.json"
    assert pop_file.exists()
    if os.name != "nt":
        assert (os.stat(pop_file).st_mode & 0o777) == 0o600

    ident2 = load_or_create_identity()
    assert ident2["device_id"] == p1["device_id"] == get_device_id()
    assert ident2["p256_pk_b64"] == p1["p256_pk_b64"]

    hdr2 = build_pop_header_value("GET", "https://auth.imperal.io/v1/auth/me?foo=1", b"")
    p2 = _decode_b64url_json(hdr2)
    assert p2["device_id"] == p1["device_id"]
    assert p2["nonce"] != p1["nonce"]


def test_auth_headers_and_httpx_request_hook():
    assert bearer_headers("") == {}
    assert bearer_headers("tok123") == {"Authorization": "Bearer tok123"}

    hdrs = auth_headers("tok123", "GET", "/v1/agents/live-sessions", extra={"X-Test": "1"})
    assert hdrs["Authorization"] == "Bearer tok123"
    assert hdrs["X-Test"] == "1"
    assert POP_HEADER in hdrs
    assert POP_HEADER in pop_headers("POST", "/v1/auth/logout", b"{}")

    req = httpx.Request("POST", "https://auth.imperal.io/v1/agents/s1/poke", content=b'{"reason":"user_poke"}')
    sign_httpx_request(req)
    assert POP_HEADER in req.headers
    first_val = req.headers[POP_HEADER]
    # Idempotent: does not overwrite an existing proof header
    sign_httpx_request(req)
    assert req.headers[POP_HEADER] == first_val


@pytest.mark.asyncio
async def test_async_pop_request_hook_signs_request():
    req = httpx.Request("GET", "https://auth.imperal.io/v1/auth/me")
    await async_pop_request_hook(req)
    assert POP_HEADER in req.headers


# ── Hybrid Post-Quantum KEM (X25519-MLKEM768 / X25519) ───────────────────────


def test_kem_roundtrip_matches_gateway_hkdf():
    server_x_sk = x25519.X25519PrivateKey.generate()
    server_x_pk = server_x_sk.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )

    if pq_kem_available():
        from kyber_py.ml_kem import ML_KEM_768

        server_ml_ek, server_ml_dk = ML_KEM_768.keygen()
        server_key = {
            "kid": "kem-hybrid-1",
            "alg": KEM_ALG_HYBRID,
            "x25519_pk_b64": base64.b64encode(server_x_pk).decode("ascii"),
            "mlkem768_pk_b64": base64.b64encode(server_ml_ek).decode("ascii"),
        }
        binding, client_shared = encapsulate_kem_key(server_key)
        assert binding["alg"] == KEM_ALG_HYBRID
        assert binding["kid"] == "kem-hybrid-1"
        peer_x = x25519.X25519PublicKey.from_public_bytes(
            base64.b64decode(binding["ct_x25519_b64"])
        )
        ss_x = server_x_sk.exchange(peer_x)
        ss_ml = ML_KEM_768.decaps(server_ml_dk, base64.b64decode(binding["ct_mlkem768_b64"]))
        server_shared = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"imperal-pq-v1",
            info=b"X25519-MLKEM768",
        ).derive(ss_x + ss_ml)
        assert client_shared == server_shared

    # X25519-only fallback must always match gateway HKDF
    x_only_key = {
        "kid": "kem-x25519-1",
        "alg": KEM_ALG_X25519,
        "x25519_pk_b64": base64.b64encode(server_x_pk).decode("ascii"),
    }
    binding_x, shared_x = encapsulate_kem_key(x_only_key)
    assert binding_x["alg"] == KEM_ALG_X25519
    assert binding_x["kid"] == "kem-x25519-1"
    peer_x2 = x25519.X25519PublicKey.from_public_bytes(
        base64.b64decode(binding_x["ct_x25519_b64"])
    )
    server_shared_x = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"imperal-pq-v1",
        info=b"X25519",
    ).derive(server_x_sk.exchange(peer_x2))
    assert shared_x == server_shared_x


@respx.mock
@pytest.mark.asyncio
async def test_fetch_kem_binding_caches_and_fails_soft():
    server_x_sk = x25519.X25519PrivateKey.generate()
    server_x_pk = server_x_sk.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    route = respx.get("https://auth.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(
            200,
            json={
                "kem_keys": [
                    {
                        "kid": "k1",
                        "alg": KEM_ALG_X25519,
                        "x25519_pk_b64": base64.b64encode(server_x_pk).decode("ascii"),
                    }
                ]
            },
        )
    )
    b1 = await fetch_kem_binding("https://auth.test")
    b2 = await fetch_kem_binding("https://auth.test")
    assert b1 is not None and b2 is not None
    assert b1["kid"] == "k1" and b2["kid"] == "k1"
    # Fresh ephemeral key per refresh, single cached discovery call
    assert b1["ct_x25519_b64"] != b2["ct_x25519_b64"]
    assert route.call_count == 1

    # Fail-soft on gateway without auth-config
    respx.get("https://old.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(404)
    )
    assert await fetch_kem_binding("https://old.test") is None
