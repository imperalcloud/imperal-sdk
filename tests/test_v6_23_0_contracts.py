# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Contract & unit tests for imperal-sdk v6.23.0 (Master Spec v1.1).

Covers:
- P0 forward-compatible Billing & SDK response models (`PaymentMethod.provider`,
  `from_dict()` ignoring additive Gateway fields, Pydantic `extra="ignore"`).
- Modular Billing (`PaymentProviderInfo`, `CheckoutSession`, `BillingClient`
  provider/checkout routes, `BillingProtocol` & `MockBilling` alignment).
- 4 Transport Lanes (`TransportLane`, `X-Imperal-Lane`, per-lane pools, strict
  idempotent retry policy).
- `StreamFrameV1` multiplexed envelope & `RealtimeClient.stream_frames_v1`.
- Local-First Mutation Contract (`MutationReceipt`, `GatewayClient._mutate`).
- Canonical Zero-Worker UI module (`imperal_sdk.view_spec`).
"""
from __future__ import annotations

import json
import httpx
import pytest

respx = pytest.importorskip("respx")

import imperal_sdk
from imperal_sdk._gateway import (
    GatewayClient,
    MutationReceipt,
    SSEFrame,
    StreamFrameV1,
    TRANSPORT_LANE_SPECS,
    TransportLane,
    is_idempotent_method,
    normalize_transport_lane,
)
from imperal_sdk.billing.client import BillingClient
from imperal_sdk.context import BillingProtocol
from imperal_sdk.realtime import RealtimeClient
from imperal_sdk.testing.mock_context import MockBilling
from imperal_sdk.types.models import (
    AutoTopupSettings,
    ChangePlanResult,
    CheckoutSession,
    PaymentMethod,
    PaymentProviderInfo,
    PaymentRecord,
    PlanInfo,
    SetupIntentResult,
    TopupResult,
)
from imperal_sdk.types.pagination import Page
from imperal_sdk.types.store_contracts import ListUsersRequest, ListUsersResponse
from imperal_sdk import view_spec

_GW = "https://gw.test"


# ── 1. P0 Forward-Compatible Billing & Modular Billing ──────────────────── #


def test_payment_method_from_dict_supports_provider_and_ignores_extra_fields():
    pm = PaymentMethod.from_dict({
        "id": "pm_live_1",
        "type": "card",
        "brand": "mastercard",
        "last4": "5555",
        "exp_month": 9,
        "exp_year": 2029,
        "is_default": True,
        "provider": "stripe",
        "status": "active",
        "metadata": {"country": "NL"},
        "future_gateway_field": "must_not_crash",
        "fingerprint": "fp_abc",
    })
    assert pm.id == "pm_live_1"
    assert pm.provider == "stripe"
    assert pm.status == "active"
    assert pm.metadata == {"country": "NL"}

    # Explicit None for fields with non-None defaults keeps defaults safely.
    pm_defaults = PaymentMethod.from_dict({
        "id": "pm_2",
        "provider": None,
        "status": None,
        "metadata": None,
    })
    assert pm_defaults.provider == "stripe"
    assert pm_defaults.status == "active"
    assert pm_defaults.metadata == {}


def test_payment_provider_info_aliases_and_checkout_session_from_dict():
    p1 = PaymentProviderInfo.from_dict({
        "code": "paypal",
        "name": "PayPal",
        "enabled": True,
        "status": "active",
        "flow_type": "redirect_url",
        "capabilities": ["hosted_checkout", "subscriptions"],
        "currencies": ["usd", "eur"],
        "min_amount_cents": 500,
        "icon": "paypal",
        "badge": "Popular",
        "unknown_extra": 123,
    })
    assert p1.id == "paypal"
    assert p1.code == "paypal"
    assert p1.provider_id == "paypal"
    assert p1.flow_type == "redirect_url"
    assert p1.min_amount_cents == 500

    p2 = PaymentProviderInfo.from_dict({"provider_id": "cryptomus", "name": "Cryptomus"})
    assert p2.id == "cryptomus"

    cs = CheckoutSession.from_dict({
        "provider": "cryptomus",
        "mode": "crypto_address",
        "crypto_address": "0xabc123",
        "crypto_amount": "19.99",
        "crypto_currency": "USDT",
        "payment_intent_id": "pi_crypto_1",
        "expires_at": "2027-01-01T01:00:00Z",
        "extra_nested": {"ignored": True},
    })
    assert cs.provider == "cryptomus"
    assert cs.mode == "crypto_address"
    assert cs.crypto_address == "0xabc123"
    assert cs.crypto_currency == "USDT"


@respx.mock
async def test_payment_provider_info_parses_live_gateway_shape_and_default_provider():
    live_payload = {
        "default_provider": "stripe",
        "providers": [
            {
                "id": "stripe",
                "label": "Card (Stripe)",
                "kind": "card",
                "flow": "embedded_elements",
                "enabled": True,
                "capabilities": {
                    "topup": True,
                    "subscriptions": True,
                    "saved_methods": True,
                    "off_session": True,
                    "auto_topup": True,
                    "setup_intent": True,
                    "billing_portal": True,
                    "refunds": True,
                    "currencies": ["usd"],
                },
                "client_config": {"publishable_key": "pk_live_example"},
            },
            {
                "id": "paypal",
                "label": "PayPal",
                "kind": "wallet",
                "flow": "redirect_url",
                "enabled": False,
                "capabilities": {"topup": True, "currencies": ["usd", "eur"]},
                "client_config": {},
            },
        ],
    }
    respx.get(f"{_GW}/v1/billing/payment-providers").mock(
        return_value=httpx.Response(200, json=live_payload)
    )
    client = BillingClient(gateway_url=_GW, service_token="svc_tok", user_id="imp_u_1")
    providers = await client.list_payment_providers(include_disabled=True)
    assert len(providers) == 2

    stripe = providers[0]
    assert stripe.id == "stripe"
    assert stripe.name == "Card (Stripe)"
    assert stripe.label == "Card (Stripe)"
    assert stripe.kind == "card"
    assert stripe.flow_type == "embedded_elements"
    assert stripe.flow == "embedded_elements"
    assert stripe.status == "active"
    assert stripe.is_default is True
    assert stripe.currencies == ["usd"]
    assert stripe.supports("saved_methods") is True
    assert stripe.supports("crypto") is False
    assert stripe.client_config == {"publishable_key": "pk_live_example"}

    paypal = providers[1]
    assert paypal.id == "paypal"
    assert paypal.status == "disabled"
    assert paypal.is_default is False
    assert paypal.currencies == ["usd", "eur"]
    assert paypal.supports("topup") is True


def test_other_billing_models_from_dict_ignore_unknown_fields():
    assert SetupIntentResult.from_dict({"client_secret": "cs", "provider": "stripe", "x": 1}).provider == "stripe"
    assert ChangePlanResult.from_dict({"action": "upgrade", "plan": "pro", "succeeded": True, "x": 1}).succeeded is True
    assert TopupResult.from_dict({"payment_intent_id": "pi_1", "provider": "paypal", "redirect_url": "https://pp.test", "x": 1}).redirect_url == "https://pp.test"
    assert PaymentRecord.from_dict({"payment_intent_id": "pi_2", "provider": "cryptomus", "amount_cents": 1000, "x": 1}).provider == "cryptomus"
    assert PlanInfo.from_dict({"id": "pro", "name": "Pro", "price": 29.0, "x": 1}).id == "pro"
    assert AutoTopupSettings.from_dict({"enabled": True, "threshold_pct": 25, "x": 1}).threshold_pct == 25


def test_pydantic_gateway_response_models_ignore_extra_fields():
    req = ListUsersRequest.model_validate({
        "collection": "items",
        "extension_id": "notes",
        "tenant_id": "default",
        "limit": 100,
        "future_gateway_hint": True,
    })
    assert req.collection == "items" and req.limit == 100

    users = ListUsersResponse.model_validate({
        "user_ids": ["imp_u_1"],
        "next_cursor": None,
        "extra_gateway_meta": {"v": 2},
    })
    assert users.user_ids == ["imp_u_1"]

    page = Page[dict].model_validate({
        "data": [{"id": "1"}],
        "total": 1,
        "has_more": False,
        "cursor": None,
        "server_seq": 42,
    })
    assert page.total == 1 and page.data == [{"id": "1"}]


@respx.mock
async def test_billing_client_modular_routes_and_forward_compat():
    respx.get(f"{_GW}/v1/billing/internal/payment-methods/imp_u_1").mock(
        return_value=httpx.Response(
            200,
            json=[{
                "id": "pm_1",
                "type": "card",
                "brand": "visa",
                "last4": "4242",
                "exp_month": 12,
                "exp_year": 2030,
                "is_default": True,
                "provider": "stripe",
                "status": "active",
                "unknown_field": "ignored",
            }],
        )
    )
    providers_route = respx.get(f"{_GW}/v1/billing/payment-providers").mock(
        return_value=httpx.Response(
            200,
            json={
                "providers": [
                    {
                        "id": "stripe",
                        "name": "Stripe",
                        "enabled": True,
                        "status": "active",
                        "flow_type": "embedded_intent",
                        "capabilities": ["saved_methods", "auto_topup"],
                        "currencies": ["usd", "eur"],
                    },
                    {
                        "code": "paypal",
                        "name": "PayPal",
                        "enabled": True,
                        "status": "active",
                        "flow_type": "redirect_url",
                        "capabilities": ["hosted_checkout"],
                        "currencies": ["usd"],
                    },
                ]
            },
        )
    )
    checkout_route = respx.post(f"{_GW}/v1/billing/checkout").mock(
        return_value=httpx.Response(
            200,
            json={
                "provider": "paypal",
                "mode": "redirect_url",
                "redirect_url": "https://paypal.example/checkout/123",
                "payment_intent_id": "pi_pp_1",
            },
        )
    )
    confirm_route = respx.post(f"{_GW}/v1/billing/checkout/confirm").mock(
        return_value=httpx.Response(200, json={"ok": True, "plan": "pro"})
    )
    setup_route = respx.post(f"{_GW}/v1/billing/payment-methods/setup").mock(
        return_value=httpx.Response(
            200,
            json={"client_secret": "seti_1", "publishable_key": "pk_1", "provider": "stripe"},
        )
    )
    topup_route = respx.post(f"{_GW}/v1/billing/topup").mock(
        return_value=httpx.Response(
            200,
            json={"payment_intent_id": "pi_top_1", "provider": "cryptomus", "redirect_url": "https://pay.cryptomus.test/1"},
        )
    )

    client = BillingClient(gateway_url=_GW, service_token="svc", user_id="imp_u_1")
    assert isinstance(client, BillingProtocol)

    pms = await client.list_payment_methods()
    assert len(pms) == 1 and pms[0].provider == "stripe" and pms[0].last4 == "4242"

    providers = await client.list_payment_providers(capability="hosted_checkout", include_disabled=True)
    assert [p.id for p in providers] == ["stripe", "paypal"]
    assert providers_route.calls.last.request.url.params["capability"] == "hosted_checkout"

    session = await client.checkout(
        "pro",
        "yearly",
        provider="paypal",
        purchase_key="pk_plan_pro",
        idempotency_key="idem_checkout_1",
    )
    assert session.provider == "paypal" and session.mode == "redirect_url"
    chk_req = checkout_route.calls.last.request
    assert chk_req.headers["Idempotency-Key"] == "idem_checkout_1"
    assert json.loads(chk_req.content) == {
        "plan": "pro",
        "period": "yearly",
        "provider": "paypal",
        "purchase_key": "pk_plan_pro",
    }

    conf = await client.confirm_checkout("pi_pp_1")
    assert conf["ok"] is True
    assert json.loads(confirm_route.calls.last.request.content) == {"payment_intent_id": "pi_pp_1"}

    si = await client.create_setup_intent(provider="stripe", plan="pro", period="monthly")
    assert si.provider == "stripe" and si.client_secret == "seti_1"
    assert setup_route.calls.last.request.url.params["provider"] == "stripe"

    tp = await client.topup(tokens=10000, price_cents=1000, provider="cryptomus")
    assert tp.provider == "cryptomus"
    assert json.loads(topup_route.calls.last.request.content)["provider"] == "cryptomus"


async def test_mock_billing_conforms_to_billing_protocol():
    mock = MockBilling()
    assert isinstance(mock, BillingProtocol)
    providers = await mock.list_payment_providers()
    assert len(providers) == 1 and providers[0].id == "stripe"
    sess = await mock.checkout("pro", "monthly", provider="paypal")
    assert sess.provider == "paypal" and sess.mode == "redirect_url"
    conf = await mock.confirm_checkout(sess.payment_intent_id)
    assert conf["ok"] is True


# ── 2. 4 Transport Lanes, Retry Safety, StreamFrameV1 & Local-First ─────── #


def test_transport_lane_normalization_and_specs():
    assert int(TransportLane.CONTROL) == 0
    assert int(TransportLane.INTERACTIVE) == 1
    assert int(TransportLane.DATA) == 2
    assert int(TransportLane.BACKGROUND) == 3

    assert TransportLane.CONTROL.wire_name == "control"
    assert TransportLane.INTERACTIVE.label == "interactive"
    assert set(TRANSPORT_LANE_SPECS.keys()) == set(TransportLane)

    assert normalize_transport_lane(0) is TransportLane.CONTROL
    assert normalize_transport_lane("1") is TransportLane.INTERACTIVE
    assert normalize_transport_lane("DATA") is TransportLane.DATA
    assert normalize_transport_lane("background") is TransportLane.BACKGROUND

    for bad in (True, 4, -1, "realtime", 3.14):
        with pytest.raises(ValueError):
            normalize_transport_lane(bad)  # type: ignore[arg-type]


def test_strict_idempotent_retry_policy():
    assert is_idempotent_method("GET") is True
    assert is_idempotent_method("HEAD") is True
    assert is_idempotent_method("OPTIONS") is True

    # PUT is retried ONLY with explicit Idempotency-Key.
    assert is_idempotent_method("PUT") is False
    assert is_idempotent_method("PUT", headers={"Idempotency-Key": "k-1"}) is True

    # POST / PATCH / DELETE are NEVER blindly retried.
    for method in ("POST", "PATCH", "DELETE"):
        assert is_idempotent_method(method) is False
        assert is_idempotent_method(method, headers={"Idempotency-Key": "k-1"}) is False
        assert is_idempotent_method(method, idempotent=True) is True


def test_stream_frame_v1_roundtrip_and_lane_coercion():
    f_int = StreamFrameV1.from_dict({
        "v": 1,
        "event_id": "evt_1",
        "lane": 0,
        "scope": "consent",
        "type": "consent.requested",
        "seq": 42,
        "client_msg_id": "cm_1",
        "entity_id": "conv_9",
        "ts": "2027-01-01T00:00:00Z",
        "payload": {"tool": "bash"},
    })
    assert f_int.lane == 0
    assert f_int.transport_lane is TransportLane.CONTROL
    assert f_int.seq == 42
    d = f_int.to_dict()
    assert d["lane"] == 0 and isinstance(d["lane"], int)
    assert d["client_msg_id"] == "cm_1"

    f_str = StreamFrameV1.from_dict({"lane": "background", "type": "sync.reset_required"})
    assert f_str.lane == 3
    assert f_str.transport_lane is TransportLane.BACKGROUND
    assert f_str.is_reset_required is True

    sse = SSEFrame(
        event="message.created",
        id="evt_99",
        data={"lane": "interactive", "scope": "conversation", "seq": 7, "payload": {"text": "hi"}},
    )
    sf = sse.to_stream_frame_v1()
    assert sf.event_id == "evt_99"
    assert sf.lane == 1
    assert sf.type == "message.created"
    assert sf.payload == {"text": "hi"}


@respx.mock
async def test_gateway_mutate_sends_local_first_headers_and_returns_receipt():
    route = respx.post(f"{_GW}/v1/conversations/conv_1/messages").mock(
        return_value=httpx.Response(
            200,
            headers={"ETag": '"etag-v2"'},
            json={
                "canonical_id": "msg_srv_10",
                "server_seq": 10,
                "client_mutation_id": "mut_local_1",
                "ok": True,
            },
        )
    )
    gw = GatewayClient(
        gateway_url=_GW,
        service_token="svc",
        user_id="imp_u_1",
        extension_id="ext_a",
    )
    receipt = await gw._mutate(
        "POST",
        "/v1/conversations/conv_1/messages",
        json={"text": "hello"},
        client_mutation_id="mut_local_1",
        if_match='"etag-v1"',
        lane=TransportLane.INTERACTIVE,
    )
    assert isinstance(receipt, MutationReceipt)
    assert receipt.canonical_id == "msg_srv_10"
    assert receipt.server_seq == 10
    assert receipt.etag == '"etag-v2"'
    assert receipt.client_mutation_id == "mut_local_1"

    req = route.calls.last.request
    assert req.headers["X-Imperal-Lane"] == "interactive"
    assert req.headers["Idempotency-Key"] == "mut_local_1"
    assert req.headers["If-Match"] == '"etag-v1"'
    assert json.loads(req.content) == {"text": "hello", "client_mutation_id": "mut_local_1"}


@respx.mock
async def test_realtime_stream_frames_v1_sends_lane_and_stops_on_revocation():
    sse_body = (
        "id: cur_1\n"
        "event: message.created\n"
        'data: {"v":1,"lane":1,"scope":"conversation","type":"message.created","seq":1,"payload":{"text":"hi"}}\n\n'
        "id: cur_2\n"
        "event: session_revoked\n"
        'data: {"v":1,"lane":0,"scope":"system","type":"session_revoked","payload":{"reason":"logout"}}\n\n'
        "id: cur_3\n"
        "event: message.created\n"
        'data: {"v":1,"lane":1,"scope":"conversation","type":"message.created","seq":2,"payload":{"text":"never"}}\n\n'
    )
    route = respx.get(f"{_GW}/v1/events/stream").mock(
        return_value=httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_body.encode("utf-8"),
        )
    )
    rt = RealtimeClient(gateway_url=_GW, service_token="svc", user_id="imp_u_1")
    frames = [
        f async for f in rt.stream_frames_v1(
            scopes=["conversation", "system"],
            last_event_id="cur_0",
            lane=TransportLane.INTERACTIVE,
        )
    ]
    assert len(frames) == 2
    assert frames[0].event_id == "cur_1" and frames[0].lane == 1
    assert frames[1].type == "session_revoked" and frames[1].is_revocation is True

    req = route.calls.last.request
    assert req.headers["X-Imperal-Lane"] == "interactive"
    assert req.headers["Last-Event-ID"] == "cur_0"


# ── 3. Canonical Zero-Worker ViewSpec Module & Root Exports ─────────────── #


def test_canonical_view_spec_builders_and_validators():
    tv = view_spec.table_view(
        "invoices",
        "Invoices",
        source=view_spec.store_source("invoices", sort="-created_at", limit=50),
        columns=[{"key": "number", "label": "Invoice #", "kind": "text", "sortable": True}],
        actions=[{"id": "create_inv", "label": "New", "command": "create_invoice", "variant": "primary"}],
        priority="critical",
        skeleton={"variant": "table", "rows": 6, "height": "320px"},
    )
    assert tv.layout == "table"
    assert tv.source is not None and tv.source.collection == "invoices"
    assert tv.to_manifest()["schema_version"] == 1

    lv = view_spec.list_view("tasks", "Tasks", source=view_spec.command_source("list_tasks"))
    assert lv.layout == "list"

    fv = view_spec.form_view(
        "settings",
        "Settings",
        fields=[{"name": "api_url", "label": "API URL", "kind": "url", "required": True}],
        source=view_spec.signal_source("settings.changed"),
    )
    assert fv.layout == "form"

    dv = view_spec.dashboard_view(
        "overview",
        "Overview",
        blocks=[{"id": "summary", "kind": "metrics", "source": view_spec.static_source({"ok": 1})}],
    )
    assert dv.layout == "dashboard"

    cr = view_spec.command_result("Saved", data={"id": "1"}, refresh_views=["invoices"])
    assert cr.ok is True and cr.refresh_views == ["invoices"]

    assert view_spec.validate_view_spec(tv.to_manifest()).view_id == "invoices"
    assert view_spec.validate_command_result(cr.to_dict()).message == "Saved"

    with pytest.raises(Exception):
        view_spec.validate_view_spec({"view_id": "bad", "title": "Bad", "unknown_extra": 1})


def test_v6_23_0_top_level_exports_and_version():
    version_parts = tuple(int(p) for p in imperal_sdk.__version__.split(".")[:3])
    assert version_parts >= (6, 23, 1)
    assert imperal_sdk.CheckoutSession is CheckoutSession
    assert imperal_sdk.PaymentProviderInfo is PaymentProviderInfo
    assert imperal_sdk.TransportLane is TransportLane
    assert imperal_sdk.StreamFrameV1 is StreamFrameV1
    assert imperal_sdk.MutationReceipt is MutationReceipt
    assert imperal_sdk.view_spec is view_spec
