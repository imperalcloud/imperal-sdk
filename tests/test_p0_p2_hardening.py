# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Regression & contract tests for SDK 6.20.0 P0-P2 security and reliability fixes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest

respx = pytest.importorskip("respx")

from imperal_sdk import ui
from imperal_sdk.errors import APIError, AuthError
from imperal_sdk.oauth_state import (
    BadOAuthState,
    build_oauth_state,
    verify_oauth_state,
)
from imperal_sdk.security.call_token import (
    CallTokenError,
    mint_call_token,
    verify_call_token_multi_use,
)
from imperal_sdk.security.deactivation_guard import (
    DeactivatedUserBlockedException,
    DeactivationGuard,
)
from imperal_sdk.signals.client import SignalsClient
from imperal_sdk.storage.client import StorageClient
from imperal_sdk.ui.base import UINode, validate_safe_classname, validate_safe_url


# === P0-1: SignalsClient headers & acting-user enforcement =================


@respx.mock
async def test_signals_client_sends_canonical_service_and_acting_user_headers():
    route = respx.post("http://gw/api/v1/signals/emit").mock(
        return_value=httpx.Response(200, json={"ok": True, "key": "tasks.count"})
    )
    client = SignalsClient(
        gateway_url="http://gw",
        service_token="svc-secret",
        user_id="imp_u_alice",
        tenant_id="tenant-1",
        extension_id="tasks",
    )
    res = await client.emit("tasks.count", 5, source="sync")
    assert res["ok"] is True
    assert res["remote_delivered"] is True
    assert route.called
    req = route.calls.last.request
    assert req.headers["x-service-token"] == "svc-secret"
    assert req.headers["x-acting-user"] == "imp_u_alice"
    assert req.headers["x-tenant-id"] == "tenant-1"
    assert req.headers["x-extension-id"] == "tasks"


@respx.mock
async def test_signals_client_blocks_missing_acting_user_and_surfaces_auth_errors():
    client = SignalsClient(gateway_url="http://gw", service_token="svc-secret")
    res = await client.emit("tasks.count", 1)
    assert res["ok"] is False
    assert res["error"] == "missing_acting_user"

    with pytest.raises(ValueError, match="X-Acting-User"):
        await client.emit("tasks.count", 1, raise_on_error=True)

    respx.post("http://gw/api/v1/signals/emit").mock(
        return_value=httpx.Response(403, text="forbidden")
    )
    scoped = client.for_user("imp_u_bob")
    with pytest.raises(AuthError):
        await scoped.emit("tasks.count", 1, raise_on_error=True)

    respx.post("http://gw/api/v1/signals/emit").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(APIError):
        await scoped.emit("tasks.count", 1, raise_on_error=True)


# === P0-3: StorageClient canonical headers & for_user ======================


@respx.mock
async def test_storage_client_sends_service_token_and_acting_user():
    upload_route = respx.post("http://gw/v1/internal/storage/upload").mock(
        return_value=httpx.Response(200, json={"url": "/storage/t/ext/a.txt", "size": 3})
    )
    download_route = respx.get("http://gw/v1/internal/storage/download").mock(
        return_value=httpx.Response(200, content=b"abc")
    )
    client = StorageClient(
        gateway_url="http://gw",
        service_token="svc-secret",
        extension_id="notes",
        tenant_id="default",
        user_id="imp_u_alice",
    )
    info = await client.upload("a.txt", b"abc", "text/plain")
    assert info.size == 3
    assert upload_route.calls.last.request.headers["x-service-token"] == "svc-secret"
    assert upload_route.calls.last.request.headers["x-acting-user"] == "imp_u_alice"
    assert upload_route.calls.last.request.headers["x-extension-id"] == "notes"

    bob = client.for_user("imp_u_bob")
    raw = await bob.download("a.txt")
    assert raw == b"abc"
    assert download_route.calls.last.request.headers["x-acting-user"] == "imp_u_bob"

    sys_client = client.for_user("__system__")
    await sys_client.download("a.txt")
    assert "x-acting-user" not in download_route.calls.last.request.headers


# === P0-5: oauth_state iat / exp / nonce / replay ==========================


def test_oauth_state_roundtrip_expiry_and_replay(monkeypatch):
    monkeypatch.setenv("IMPERAL_OAUTH_STATE_SECRET", "super-secret-oauth-key-123")
    state = build_oauth_state("ext-a", "imp_u_1", "default", "google", ttl_seconds=60)
    claims = verify_oauth_state(state)
    assert claims["app_id"] == "ext-a"
    assert claims["user_id"] == "imp_u_1"
    assert claims["provider"] == "google"
    assert isinstance(claims["iat"], int)
    assert claims["exp"] == claims["iat"] + 60
    assert isinstance(claims["nonce"], str) and len(claims["nonce"]) >= 16

    # Expired state rejected
    with pytest.raises(BadOAuthState, match="expired"):
        verify_oauth_state(state, now=claims["exp"])

    # Replay protection via consume_nonce
    seen: set[str] = set()

    def _consume(nonce: str, ttl: int) -> bool:
        assert ttl > 0
        if nonce in seen:
            return False
        seen.add(nonce)
        return True

    verify_oauth_state(state, consume_nonce=_consume)
    with pytest.raises(BadOAuthState, match="replayed"):
        verify_oauth_state(state, consume_nonce=_consume)

    # Legacy token without iat/exp/nonce rejected by default, accepted if require_exp=False
    legacy_payload = base64.urlsafe_b64encode(
        json.dumps(
            {"app_id": "ext-a", "user_id": "imp_u_1", "tenant_id": "default", "provider": "google"}
        ).encode()
    ).decode().rstrip("=")
    legacy_sig = base64.urlsafe_b64encode(
        hmac.new(b"super-secret-oauth-key-123", legacy_payload.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    legacy_token = f"{legacy_payload}.{legacy_sig}"

    with pytest.raises(BadOAuthState, match="iat/exp/nonce"):
        verify_oauth_state(legacy_token)
    legacy_data = verify_oauth_state(legacy_token, require_exp=False)
    assert legacy_data["app_id"] == "ext-a"


# === P0-6: DeactivationGuard fail-closed, SCAN, bounded LRU ================


class _BrokenRedis:
    def sismember(self, *args, **kwargs):
        raise ConnectionError("redis down")


class _ScanOnlyRedis:
    def __init__(self) -> None:
        self.keys_called = False
        self.scan_called = False
        self.deleted: list[str] = []
        self.kv = {
            "imperal:session:imp_u_1:abc": "1",
            "imperal:bind:telegram:42": b"imp_u_1",
            "imperal:bind:telegram:99": b"imp_u_other",
        }

    def sadd(self, *args, **kwargs):
        return 1

    def hset(self, *args, **kwargs):
        return 1

    def keys(self, pattern):
        self.keys_called = True
        raise AssertionError("KEYS * must never be called when scan_iter exists")

    def scan_iter(self, match=None, count=200):
        self.scan_called = True
        prefix = (match or "").rstrip("*")
        for k in list(self.kv):
            if k.startswith(prefix):
                yield k

    def get(self, k):
        return self.kv.get(k)

    def delete(self, k):
        self.deleted.append(k)
        self.kv.pop(k, None)


def test_deactivation_guard_fail_closed_scan_and_bounded_lru():
    guard_closed = DeactivationGuard(redis_client=_BrokenRedis(), fail_closed=True)
    assert guard_closed.is_user_active("imp_u_1") is False
    with pytest.raises(DeactivatedUserBlockedException):
        guard_closed.verify_ingress_signal("imp_u_1", "telegram_message")

    guard_open = DeactivationGuard(redis_client=_BrokenRedis(), fail_closed=False)
    assert guard_open.is_user_active("imp_u_1") is True

    redis = _ScanOnlyRedis()
    guard = DeactivationGuard(redis_client=redis, max_cache_size=2, cache_ttl_seconds=60.0)
    res = guard.cascade_deactivate_user("imp_u_1", reason="audit")
    assert redis.scan_called is True
    assert redis.keys_called is False
    assert res["cleared_keys_count"] == 2
    assert "imperal:bind:telegram:99" in redis.kv

    # Bounded LRU eviction
    guard.add_to_blacklist("imp_u_2")
    guard.add_to_blacklist("imp_u_3")
    assert len(guard._local_blacklist) == 2
    assert "imp_u_1" not in guard._local_blacklist


# === P1-3: verify_call_token_multi_use =====================================


class _IncrRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, ttl: int) -> bool:
        self.ttls[key] = ttl
        return True


async def test_verify_call_token_multi_use_enforces_budget_and_ttl():
    secret = b"0123456789abcdef0123456789abcdef"
    redis = _IncrRedis()
    tok = mint_call_token("tool", "notes", "imp_u_1", ttl_seconds=60, hmac_secret=secret)

    for _ in range(3):
        claims = await verify_call_token_multi_use(
            tok, "notes", "imp_u_1", [secret], redis=redis, max_uses=3
        )
        assert claims.app_id == "notes"

    with pytest.raises(CallTokenError, match="use limit exceeded"):
        await verify_call_token_multi_use(
            tok, "notes", "imp_u_1", [secret], redis=redis, max_uses=3
        )

    long_tok = mint_call_token("tool", "notes", "imp_u_1", ttl_seconds=600, hmac_secret=secret)
    with pytest.raises(CallTokenError, match="ttl exceeds"):
        await verify_call_token_multi_use(
            long_tok, "notes", "imp_u_1", [secret], redis=redis, max_ttl_seconds=300
        )


# === P2-2 & P2-3: UI wire safety & FileUpload storage_ref default ==========


def test_ui_url_classname_fileupload_and_bounds_hardening():
    from imperal_sdk.ui.base import MAX_UI_BYTES, MAX_UI_DEPTH, MAX_UI_NODES

    assert MAX_UI_DEPTH == 16
    assert MAX_UI_NODES == 1_500
    assert MAX_UI_BYTES == 256 * 1024

    assert validate_safe_url("https://imperal.io/docs") == "https://imperal.io/docs"
    assert validate_safe_url("/v1/files/doc_1/img.png") == "/v1/files/doc_1/img.png"
    assert validate_safe_url("/ext/notes", allow_internal_path=True) == "/ext/notes"
    assert validate_safe_url("mailto:admin@imperal.io", allow_mailto=True) == "mailto:admin@imperal.io"

    for bad in (
        "http://imperal.io/insecure",
        "/ext/notes",
        "/v1/files/../etc/passwd",
        "javascript:alert(1)",
        "data:text/html,<script>",
        "//evil.com/x",
        "java\nscript:1",
    ):
        with pytest.raises(ValueError):
            validate_safe_url(bad)

    with pytest.raises(ValueError):
        validate_safe_url("/ext/../admin", allow_internal_path=True)

    # Strict design-token allowlist for className (blocks arbitrary & spoofing classes)
    assert validate_safe_classname("flex items-center gap-2 imp-card text-primary") == (
        "flex items-center gap-2 imp-card text-primary"
    )
    for bad_cls in ("foo; color: red", "fixed inset-0 z-50", "bg-[url(https://evil.example)]", "arbitrary-class"):
        with pytest.raises(ValueError):
            validate_safe_classname(bad_cls)

    with pytest.raises(ValueError):
        ui.Stack([], className="fixed inset-0")
    with pytest.raises(ValueError):
        ui.Grid([], className="arbitrary-grid")
    with pytest.raises(ValueError):
        ui.Html("<script>alert(1)</script>", sandbox=False)
    with pytest.raises(ValueError):
        ui.Link("click", href="javascript:alert(1)")
    with pytest.raises(ValueError):
        ui.Image(src="data:image/svg+xml,<svg/>")
    with pytest.raises(ValueError):
        ui.Image(src="http://insecure.example/a.png")
    with pytest.raises(ValueError):
        ui.Avatar(fallback="Ada", src="javascript:alert(1)")

    # FileUpload defaults to file_ref; base64 remains opt-in with DeprecationWarning
    fu_default = ui.FileUpload().to_dict()
    assert fu_default["props"]["upload_mode"] == "file_ref"
    with pytest.warns(DeprecationWarning, match="base64"):
        fu_legacy = ui.FileUpload(upload_mode="base64").to_dict()
    assert fu_legacy["props"]["upload_mode"] == "base64"
    with pytest.raises(ValueError):
        ui.FileUpload(upload_mode="inline_raw")

    # UINode depth, node-count & 256 KiB payload caps
    deep = UINode(type="Box", props={})
    cur = deep
    for _ in range(18):
        child = UINode(type="Box", props={})
        cur.props["children"] = [child]
        cur = child
    with pytest.raises(ValueError, match="nesting depth"):
        deep.to_dict()
    with pytest.raises(ValueError, match="node count"):
        deep.to_dict(max_depth=32, max_nodes=3)

    wide = UINode(type="Box", props={"children": [UINode(type="Text", props={"content": "x"}) for _ in range(1_501)]})
    with pytest.raises(ValueError, match="node count"):
        wide.to_dict()

    huge = UINode(type="Text", props={"content": "A" * (MAX_UI_BYTES + 1024)})
    with pytest.raises(ValueError, match="payload too large"):
        huge.to_dict()
