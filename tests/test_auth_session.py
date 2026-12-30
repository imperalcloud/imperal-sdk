# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Tests for canonical Zero-Trust session lifecycle in imperal_sdk.auth.session.

Covers every cross-ecosystem invariant (1:1 with Desktop keychain.rs & Gateway):
- Single-flight refresh with cross-process lock + per-event-loop asyncio.Lock
- Sibling rotated-elsewhere adoption on disk re-read — even under force=True
- HTTP 409 refresh_in_progress releases cross-process lock BEFORE backoff sleep & retries
- Terminal vs Transient error split: refusal marker written ONLY on confirmed terminal verdict
- Transient 5xx/429/409/proxy-401 NEVER mark token refused or wipe credentials
- Canonical zero-trust headers & body (X-Imperal-Proof, X-Imperal-Device-Id, X-Imperal-Surface,
  X-Imperal-Auth-Protocol, device_id, optional pq_kem)
- Fresh save() automatically clears stale refresh-refused marker
- Cross-event-loop safety (two sequential asyncio.run() calls never fail on bound lock)
- make_token_provider tracks stale_access_token across force_refresh()
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path

import httpx
import pytest

respx = pytest.importorskip("respx")

from imperal_sdk.auth import (
    AUTH_PROTOCOL_VERSION,
    POP_HEADER,
    CredentialStore,
    TerminalAuthError,
    TokenManager,
    TransientAuthError,
    is_access_token_fresh,
    is_refresh_conflict_retryable,
    jwt_exp_unix,
    make_token_provider,
    refresh_conflict_backoff_ms,
)
from imperal_sdk.auth import pop as pop_mod


def _b64url(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _fake_jwt(exp: float, sub: str = "imp_u_test") -> str:
    return f"{_b64url({'alg': 'RS256', 'typ': 'JWT'})}.{_b64url({'sub': sub, 'exp': int(exp)})}.sig"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    pop_mod.reset_caches_for_tests()
    yield
    pop_mod.reset_caches_for_tests()


def _make_store(tmp_path: Path) -> CredentialStore:
    return CredentialStore(tmp_path / ".imperal" / "credentials.json")


def test_jwt_exp_and_freshness_helpers():
    now = time.time()
    fresh_tok = _fake_jwt(now + 600)
    stale_tok = _fake_jwt(now + 10)
    assert jwt_exp_unix(fresh_tok) is not None
    assert jwt_exp_unix("not-a-jwt") is None
    assert is_access_token_fresh({"access_token": fresh_tok}, skew_s=60.0, now=now) is True
    assert is_access_token_fresh({"access_token": stale_tok}, skew_s=60.0, now=now) is False
    assert is_access_token_fresh({"access_token": "opaque", "access_expires_at": now + 300}, skew_s=60.0, now=now) is True
    assert is_access_token_fresh({"access_token": "opaque", "access_expires_at": now + 10}, skew_s=60.0, now=now) is False


def test_conflict_classifier_and_backoff_parity():
    c409 = {
        "detail": "Concurrent token refresh in progress; retry",
        "code": "refresh_in_progress",
        "error": "refresh_in_progress",
        "reason": "claim_race_lost",
        "terminal": False,
        "retryable": True,
    }
    assert is_refresh_conflict_retryable(409, c409) is True
    assert is_refresh_conflict_retryable(401, {"code": "refresh_in_progress", "terminal": False, "retryable": True}) is True
    assert is_refresh_conflict_retryable(503, "Service Unavailable") is False
    assert is_refresh_conflict_retryable(401, {"code": "token_revoked", "terminal": True}) is False
    assert 180 <= refresh_conflict_backoff_ms(0, jitter_seed=77) <= 330
    assert 420 <= refresh_conflict_backoff_ms(1, jitter_seed=77) <= 570
    assert 850 <= refresh_conflict_backoff_ms(2, jitter_seed=77) <= 1000


@respx.mock
@pytest.mark.asyncio
async def test_refresh_sends_canonical_zero_trust_headers_and_persists(tmp_path):
    store = _make_store(tmp_path)
    now = time.time()
    store.save(
        {
            "access_token": _fake_jwt(now - 30),
            "refresh_token": "rt_old_1",
            "access_expires_at": now - 30,
        }
    )

    respx.get("https://auth.test/v1/auth/.well-known/auth-config").mock(
        return_value=httpx.Response(404)
    )
    new_at = _fake_jwt(now + 900)
    captured = {}

    def _handle_refresh(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"access_token": new_at, "refresh_token": "rt_new_2", "expires_in": 900},
        )

    route = respx.post("https://auth.test/v1/auth/refresh").mock(side_effect=_handle_refresh)
    mgr = TokenManager(store=store, surface="terminal", client_name="webbee/0.7.60")
    tok = await mgr.ensure_access_token("https://auth.test")

    assert tok == new_at
    assert route.call_count == 1
    assert POP_HEADER.lower() in {k.lower() for k in captured["headers"]}
    assert captured["headers"]["x-imperal-surface"] == "terminal"
    assert captured["headers"]["x-imperal-auth-protocol"] == AUTH_PROTOCOL_VERSION
    assert captured["headers"]["x-imperal-device-id"] == captured["body"]["device_id"]
    assert captured["body"]["refresh_token"] == "rt_old_1"

    saved = store.load()
    assert saved is not None
    assert saved["access_token"] == new_at
    assert saved["refresh_token"] == "rt_new_2"


@pytest.mark.asyncio
async def test_force_refresh_adopts_sibling_rotated_token_without_hitting_gateway(tmp_path):
    """Root cause of CLI logouts: force=True after 401 MUST adopt a fresh token
    already rotated on disk by a sibling process (another terminal / imperal-mcp)."""
    store = _make_store(tmp_path)
    now = time.time()
    stale_at = _fake_jwt(now + 300)
    fresh_sibling_at = _fake_jwt(now + 880)

    # Disk already holds the sibling's rotated pair!
    store.save(
        {
            "access_token": fresh_sibling_at,
            "refresh_token": "rt_sibling_fresh",
            "access_expires_at": now + 880,
        }
    )

    calls = 0

    async def _boom(*_a, **_kw):
        nonlocal calls
        calls += 1
        raise AssertionError("Gateway /v1/auth/refresh must NOT be called when sibling already rotated!")

    mgr = TokenManager(store=store, refresh_fn=_boom)
    tok = await mgr.ensure_access_token("https://auth.test", force=True, stale_access_token=stale_at)
    assert tok == fresh_sibling_at
    assert calls == 0


@pytest.mark.asyncio
async def test_409_conflict_releases_machine_lock_before_sleep_and_adopts_sibling(tmp_path):
    store = _make_store(tmp_path)
    now = time.time()
    old_at = _fake_jwt(now - 10)
    sibling_at = _fake_jwt(now + 900)
    store.save({"access_token": old_at, "refresh_token": "rt_race", "access_expires_at": now - 10})

    lock_events: list[str] = []
    lock_held = False

    def _acq(_path: Path, _wait: float):
        nonlocal lock_held
        lock_held = True
        lock_events.append("acquire")
        return "fake-fd"

    def _rel(_fd):
        nonlocal lock_held
        lock_held = False
        lock_events.append("release")

    async def _sleep(_sec: float):
        # Critical zero-deadlock invariant: cross-process lock MUST be released during 409 backoff!
        assert lock_held is False, "Cross-process lock must be released BEFORE sleeping on 409!"
        lock_events.append("sleep")
        # Simulate sibling winning and writing rotated pair while we slept
        store.save({"access_token": sibling_at, "refresh_token": "rt_won", "access_expires_at": now + 900})

    attempts = 0

    async def _refresh_409(*_a, **_kw):
        nonlocal attempts
        attempts += 1
        raise TransientAuthError(
            "409 conflict",
            status_code=409,
            code="refresh_in_progress",
            is_conflict=True,
        )

    mgr = TokenManager(
        store=store,
        refresh_fn=_refresh_409,
        lock_acquire=_acq,
        lock_release=_rel,
        sleep_fn=_sleep,
    )
    tok = await mgr.ensure_access_token("https://auth.test")
    assert tok == sibling_at
    assert attempts == 1
    assert lock_events[:4] == ["acquire", "release", "sleep", "acquire"]
    assert lock_events[-1] == "release"
    assert store.is_refused("rt_race") is False


@respx.mock
@pytest.mark.asyncio
async def test_transient_errors_never_write_refused_marker_while_terminal_does(tmp_path):
    store = _make_store(tmp_path)
    now = time.time()
    store.save({"access_token": _fake_jwt(now - 5), "refresh_token": "rt_live", "access_expires_at": now - 5})
    respx.get("https://auth.test/v1/auth/.well-known/auth-config").mock(return_value=httpx.Response(404))

    # 1) 503 transient -> TransientAuthError, NOT refused
    respx.post("https://auth.test/v1/auth/refresh").mock(return_value=httpx.Response(503, text="restarting"))
    mgr = TokenManager(store=store, sibling_retry_delay_s=0.0)
    with pytest.raises(TransientAuthError):
        await mgr.ensure_access_token("https://auth.test")
    assert store.is_refused("rt_live") is False

    # 2) Non-terminal 401 (upstream proxy error) -> TransientAuthError, NOT refused
    respx.post("https://auth.test/v1/auth/refresh").mock(
        return_value=httpx.Response(401, json={"error": "upstream_timeout"})
    )
    with pytest.raises(TransientAuthError):
        await mgr.ensure_access_token("https://auth.test")
    assert store.is_refused("rt_live") is False

    # 3) Confirmed terminal 401 -> TerminalAuthError AND marks refused
    respx.post("https://auth.test/v1/auth/refresh").mock(
        return_value=httpx.Response(
            401,
            json={"code": "token_revoked", "error": "token_revoked", "terminal": True},
        )
    )
    with pytest.raises(TerminalAuthError):
        await mgr.ensure_access_token("https://auth.test")
    assert store.is_refused("rt_live") is True

    # 4) Fresh login save() automatically clears refusal marker
    fresh_at = _fake_jwt(now + 900)
    store.save({"access_token": fresh_at, "refresh_token": "rt_fresh_login", "access_expires_at": now + 900})
    assert store.is_refused("rt_live") is False
    assert await mgr.ensure_access_token("https://auth.test") == fresh_at


def test_cross_event_loop_safety_and_make_token_provider(tmp_path):
    store = _make_store(tmp_path)
    now = time.time()
    t1 = _fake_jwt(now + 600)
    t2 = _fake_jwt(now + 1200)
    store.save({"access_token": t1, "refresh_token": "rt_1", "access_expires_at": now + 600})

    calls = 0

    async def _refresh(*_a, **_kw):
        nonlocal calls
        calls += 1
        return {"access_token": t2, "refresh_token": "rt_2", "expires_in": 1200}

    mgr = TokenManager(store=store, refresh_fn=_refresh)
    provider = make_token_provider("https://auth.test", manager=mgr)

    # Run on loop 1
    assert asyncio.run(provider()) == t1
    # Simulate sibling rotating on disk between loops
    store.save({"access_token": t2, "refresh_token": "rt_2", "access_expires_at": now + 1200})
    # Run force_refresh on a BRAND-NEW loop 2: must adopt t2 cleanly without loop error or refresh call
    assert asyncio.run(provider.force_refresh()) == t2
    assert calls == 0


@respx.mock
@pytest.mark.asyncio
async def test_empty_401_is_transient_and_sets_client_user_agent(tmp_path):
    """Empty 401 (proxy/edge drop) must NEVER write refresh-refused poison pill;
    refresh requests must also carry an explicit client User-Agent (never python-httpx)."""
    store = _make_store(tmp_path)
    now = time.time()
    store.save({"access_token": _fake_jwt(now - 5), "refresh_token": "rt_empty401", "access_expires_at": now - 5})
    respx.get("https://auth.test/v1/auth/.well-known/auth-config").mock(return_value=httpx.Response(404))

    seen_ua: list[str] = []

    def _empty_401(req: httpx.Request) -> httpx.Response:
        seen_ua.append(req.headers.get("user-agent", ""))
        return httpx.Response(401, content=b"")

    respx.post("https://auth.test/v1/auth/refresh").mock(side_effect=_empty_401)
    mgr = TokenManager(store=store, client_name="webbee/0.7.61", sibling_retry_delay_s=0.0)
    with pytest.raises(TransientAuthError):
        await mgr.ensure_access_token("https://auth.test")
    assert store.is_refused("rt_empty401") is False
    assert seen_ua == ["webbee/0.7.61"]


@respx.mock
@pytest.mark.asyncio
async def test_429_and_503_release_lock_and_honor_retry_after(tmp_path):
    store = _make_store(tmp_path)
    now = time.time()
    new_at = _fake_jwt(now + 900)
    store.save({"access_token": _fake_jwt(now - 10), "refresh_token": "rt_429", "access_expires_at": now - 10})
    respx.get("https://auth.test/v1/auth/.well-known/auth-config").mock(return_value=httpx.Response(404))
    respx.post("https://auth.test/v1/auth/refresh").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1.5"}, text="slow down"),
            httpx.Response(503, headers={"Retry-After": "0.5"}, text="restarting"),
            httpx.Response(200, json={"access_token": new_at, "refresh_token": "rt_429_next", "expires_in": 900}),
        ]
    )

    lock_held = False
    slept: list[float] = []

    def _acq(_p: Path, _w: float):
        nonlocal lock_held
        lock_held = True
        return 1

    def _rel(_fd):
        nonlocal lock_held
        lock_held = False

    async def _sleep(sec: float):
        assert lock_held is False, "Cross-process lock must be released during 429/503 Retry-After sleep!"
        slept.append(sec)

    mgr = TokenManager(
        store=store,
        client_name="imperal-mcp/0.9.38",
        lock_acquire=_acq,
        lock_release=_rel,
        sleep_fn=_sleep,
    )
    tok = await mgr.ensure_access_token("https://auth.test")
    assert tok == new_at
    assert slept == [1.5, 0.5]
    assert store.load()["refresh_token"] == "rt_429_next"


def test_normalize_machine_id_and_client_meta_headers_emit_locality(tmp_path, monkeypatch):
    from imperal_sdk.auth import client_meta_headers, get_machine_id, normalize_machine_id
    from imperal_sdk.auth.session import reset_machine_id_cache_for_tests

    # Parity with webbee-code-desktop/src-tauri/src/desktop.rs::normalize_machine_id
    assert (
        normalize_machine_id('  "A1B2C3D4-E5F6-7890-ABCD-EF1234567890"  ')
        == "a1b2c3d4e5f67890abcdef1234567890"
    )
    assert normalize_machine_id("short") is None
    assert normalize_machine_id("1234-5678") == "12345678"

    reset_machine_id_cache_for_tests()
    monkeypatch.setenv("IMPERAL_MACHINE_ID", "DEADBEEF-1122-3344-5566-778899AABBCC")
    assert get_machine_id() == "deadbeef112233445566778899aabbcc"

    hdrs = client_meta_headers(
        surface="terminal",
        client_name="webbee/0.7.61",
        device_id="pop-test-dev-1",
    )
    assert hdrs["X-Imperal-Machine-Id"] == "deadbeef112233445566778899aabbcc"
    assert hdrs["X-Imperal-Device-Id"] == "pop-test-dev-1"
    assert hdrs["X-Imperal-Surface"] == "terminal"
    assert hdrs["X-Imperal-Client"] == "webbee/0.7.61"
    assert hdrs.get("X-Imperal-Host")
    assert hdrs["X-Imperal-Host"] == hdrs["X-Imperal-Device-Name"]

    # Explicit machine_id parameter overrides environment
    hdrs_override = client_meta_headers(
        surface="mcp",
        client_name="imperal-mcp/0.9.38",
        device_id="pop-test-dev-2",
        machine_id="CAFEBABE-0011-2233-4455-667788990011",
    )
    assert hdrs_override["X-Imperal-Machine-Id"] == "cafebabe001122334455667788990011"
    reset_machine_id_cache_for_tests()

