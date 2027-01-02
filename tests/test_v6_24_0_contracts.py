"""v6.24.0 contract tests: Zero-Worker ViewSpec ETag/304 & two-phase wallet credit holds."""
from __future__ import annotations

import json

import httpx
import pytest

respx = pytest.importorskip("respx")

import imperal_sdk
from imperal_sdk.apps.client import AppsClient
from imperal_sdk.billing.client import BillingClient
from imperal_sdk.context import BillingProtocol
from imperal_sdk.testing.mock_context import MockBilling


def test_v6_24_0_version_and_protocol_parity():
    assert imperal_sdk.__version__ == "6.24.0"
    assert isinstance(MockBilling(), BillingProtocol)


@pytest.mark.asyncio
@respx.mock
async def test_apps_get_view_spec_200_and_304_with_slot():
    route_200 = respx.get("http://gw.internal/v1/extensions/notes/view-spec").mock(
        return_value=httpx.Response(
            200,
            headers={"ETag": '"vs-etag-1"'},
            json={
                "app_id": "notes",
                "etag": '"vs-etag-1"',
                "has_view_spec": True,
                "ui_mode": "view_spec",
                "slots": ["main"],
                "version": "1.0.0",
                "view_spec": {"kind": "list"},
                "views": {"main": {"kind": "list"}},
            },
        )
    )

    apps = AppsClient(
        gateway_url="http://gw.internal",
        service_token="svc-tok",
        user_id="imp_u_alice",
        extension_id="panel",
    )
    res = await apps.get_view_spec("notes", slot="main")
    assert res.not_modified is False
    assert res.status_code == 200
    assert res.etag == '"vs-etag-1"'
    assert res.data["app_id"] == "notes"
    assert res.data["has_view_spec"] is True
    assert route_200.called
    req = route_200.calls.last.request
    assert req.url.params.get("slot") == "main"
    assert req.headers.get("X-Service-Token") == "svc-tok"
    assert req.headers.get("X-Acting-User") == "imp_u_alice"
    assert "If-None-Match" not in req.headers

    route_304 = respx.get("http://gw.internal/v1/extensions/notes/view-spec").mock(
        return_value=httpx.Response(304, headers={"ETag": '"vs-etag-1"'})
    )
    cached = await apps.get_view_spec("notes", slot="main", if_none_match='"vs-etag-1"')
    assert cached.not_modified is True
    assert cached.status_code == 304
    assert cached.data is None
    assert cached.etag == '"vs-etag-1"'
    assert route_304.calls.last.request.headers.get("If-None-Match") == '"vs-etag-1"'


@pytest.mark.asyncio
@respx.mock
async def test_billing_wallet_hold_lifecycle():
    r_reserve = respx.post("http://gw.internal/v1/internal/billing/wallet/hold/reserve").mock(
        return_value=httpx.Response(200, json={"status": "reserved", "hold_key": "hold-1", "amount": 500})
    )
    r_settle = respx.post("http://gw.internal/v1/internal/billing/wallet/hold/settle").mock(
        return_value=httpx.Response(200, json={"status": "settled", "hold_key": "hold-1", "actual_amount": 320})
    )
    r_release = respx.post("http://gw.internal/v1/internal/billing/wallet/hold/release").mock(
        return_value=httpx.Response(200, json={"status": "released", "hold_key": "hold-2"})
    )
    r_expire = respx.post("http://gw.internal/v1/internal/billing/wallet/hold/expire").mock(
        return_value=httpx.Response(200, json={"expired": 3})
    )

    billing = BillingClient(
        gateway_url="http://gw.internal",
        service_token="svc-secret",
        user_id="imp_u_alice",
        extension_id="worker",
    )

    out_reserve = await billing.reserve_hold(
        500,
        "hold-1",
        reason="llm",
        ttl_seconds=180,
        app_id="webbee",
        turn_id="turn-9",
        metadata={"model": "gemini-3"},
    )
    assert out_reserve["status"] == "reserved"
    body_reserve = json.loads(r_reserve.calls.last.request.content)
    assert body_reserve == {
        "user_id": "imp_u_alice",
        "amount": 500,
        "hold_key": "hold-1",
        "reason": "llm",
        "ttl_seconds": 180,
        "app_id": "webbee",
        "turn_id": "turn-9",
        "metadata": {"model": "gemini-3"},
    }
    assert r_reserve.calls.last.request.headers.get("X-Service-Token") == "svc-secret"
    assert r_reserve.calls.last.request.headers.get("X-Acting-User") == "imp_u_alice"

    out_settle = await billing.settle_hold(
        "hold-1",
        320,
        reason="llm_done",
        metadata={"tokens": 320},
    )
    assert out_settle["actual_amount"] == 320
    assert json.loads(r_settle.calls.last.request.content) == {
        "hold_key": "hold-1",
        "actual_amount": 320,
        "reason": "llm_done",
        "metadata": {"tokens": 320},
    }

    out_release = await billing.release_hold("hold-2", reason="cancelled")
    assert out_release["status"] == "released"
    assert json.loads(r_release.calls.last.request.content) == {
        "hold_key": "hold-2",
        "reason": "cancelled",
    }

    out_expire = await billing.expire_holds(limit=50)
    assert out_expire == {"expired": 3}
    assert r_expire.calls.last.request.url.params.get("limit") == "50"


@pytest.mark.asyncio
async def test_billing_wallet_hold_validation_and_mock_parity():
    billing = BillingClient(gateway_url="http://gw.internal", service_token="svc")
    with pytest.raises(ValueError, match="user_id"):
        await billing.reserve_hold(100, "h1")
    with pytest.raises(ValueError, match="hold_key"):
        await billing.reserve_hold(100, "   ", user="imp_u_alice")
    with pytest.raises(ValueError, match="hold_key"):
        await billing.settle_hold("", 10)
    with pytest.raises(ValueError, match="hold_key"):
        await billing.release_hold("")

    mock = MockBilling()
    assert (await mock.reserve_hold(200, "mh-1"))["status"] == "reserved"
    assert (await mock.settle_hold("mh-1", 150))["actual_amount"] == 150
    assert (await mock.release_hold("mh-2"))["status"] == "released"
    assert (await mock.expire_holds(limit=10))["expired"] == 0


def test_sdl_deprecated_compatibility_shim_preserves_extension_symbols():
    import importlib
    import sys

    sys.modules.pop("imperal_sdk.sdl", None)
    with pytest.warns(DeprecationWarning, match="imperal_sdk.sdl is deprecated"):
        sdl = importlib.import_module("imperal_sdk.sdl")

    for sym in (
        "Entity",
        "EntityList",
        "Ref",
        "field",
        "roles_of",
        "Categorized",
        "Bodied",
        "Versioned",
        "Prioritized",
        "WorkflowState",
        "Rated",
        "Excerptable",
        "Attached",
        "Threaded",
        "MessageState",
    ):
        assert hasattr(sdl, sym), f"Missing deprecated SDL symbol: {sym}"

