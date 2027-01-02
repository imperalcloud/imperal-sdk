# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""MockContext — drop-in Context replacement for unit testing extensions.

Usage:
    from imperal_sdk.testing import MockContext

    async def test_create_deal():
        ctx = MockContext(user_id="test_user", role="admin")
        result = await fn_create_deal(ctx, params)
        assert result.status == "success"
        assert "deals" in ctx.store._data
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from imperal_sdk.types.identity import UserContext
from imperal_sdk.context import Context, TimeContext
from imperal_sdk.errors import ExtensionError
from imperal_sdk.store.exceptions import StoreConflict
from imperal_sdk.types.models import (
    AutoTopupSettings, BalanceInfo, ChangePlanResult, CompletionResult,
    Document, FileInfo, HTTPResponse, LimitsResult, SetupIntentResult,
    SubscriptionInfo, TopupResult,
)
from imperal_sdk.types.pagination import Page


def _mock_etag(data: dict) -> str:
    """Version marker for a document, mirroring the gateway's ETag semantics.

    Production computes SHA2(CAST(data AS CHAR), 256) inside MySQL, over the
    JSON as MySQL normalised it. The mock cannot reproduce that byte-for-byte
    and deliberately does not try: what a test may rely on is the BEHAVIOUR —
    64 hex chars, changes when the data changes, stable when it does not. An
    extension must never compare an ETag against a literal; it only ever hands
    one back as if_match.

    Keeping the mock honest here matters: MockStore silently disagreeing with
    production is exactly how bug #25 stayed invisible for months.
    """
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class MockStore:
    """In-memory store for testing. Supports all StoreProtocol methods."""

    def __init__(self):
        self._data: dict[str, dict[str, dict]] = {}

    async def create(self, collection: str, data: dict) -> Document:
        if collection not in self._data:
            self._data[collection] = {}
        doc_id = str(uuid.uuid4())[:8]
        self._data[collection][doc_id] = dict(data)
        return Document(id=doc_id, collection=collection, data=dict(data),
                        etag=_mock_etag(data))

    async def get(self, collection: str, doc_id: str) -> Document | None:
        coll = self._data.get(collection, {})
        data = coll.get(doc_id)
        if data is None:
            return None
        return Document(id=doc_id, collection=collection, data=dict(data),
                        etag=_mock_etag(data))

    async def query(
        self,
        collection: str,
        where: dict | None = None,
        order_by: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page[Document]:
        coll = self._data.get(collection, {})
        docs = [
            Document(id=doc_id, collection=collection, data=dict(data))
            for doc_id, data in coll.items()
        ]
        if where:
            docs = [d for d in docs if all(d.data.get(k) == v for k, v in where.items())]
        return Page(data=docs[:limit], has_more=len(docs) > limit)

    async def update(self, collection: str, doc_id: str, data: dict, if_match: str = "") -> Document:
        if collection not in self._data:
            self._data[collection] = {}
        # Compare-and-set, same contract as the gateway: the check happens
        # against what is stored RIGHT NOW, and a mismatch writes nothing.
        # Without this the mock would happily accept a stale if_match and an
        # extension's retry loop would look correct in tests while racing in
        # production — the precise failure mode that hid bug #25.
        if if_match and doc_id in self._data[collection]:
            current = _mock_etag(self._data[collection][doc_id])
            if current != if_match:
                raise StoreConflict(doc_id=doc_id, expected_etag=if_match, current_etag=current)
        if doc_id in self._data[collection]:
            self._data[collection][doc_id].update(data)
        else:
            self._data[collection][doc_id] = dict(data)
        return Document(
            id=doc_id,
            collection=collection,
            data=dict(self._data[collection][doc_id]),
            etag=_mock_etag(self._data[collection][doc_id]),
        )

    async def delete(self, collection: str, doc_id: str) -> bool:
        coll = self._data.get(collection, {})
        if doc_id in coll:
            del coll[doc_id]
            return True
        return False

    async def count(self, collection: str, where: dict | None = None) -> int:
        coll = self._data.get(collection, {})
        if not where:
            return len(coll)
        return sum(
            1 for data in coll.values()
            if all(data.get(k) == v for k, v in where.items())
        )


class MockAI:
    """Mock AI client. Set responses per prompt pattern."""

    def __init__(self):
        self._responses: list[tuple[str, str]] = []
        self._default_response = "Mock AI response"

    def set_response(self, pattern: str, response: str) -> None:
        self._responses.append((pattern, response))

    async def complete(self, prompt: str, model: str = "", **kwargs) -> CompletionResult:
        for pattern, response in self._responses:
            if pattern in prompt:
                return CompletionResult(text=response, model=model or "mock")
        return CompletionResult(text=self._default_response, model=model or "mock")


class MockBilling:
    """Mock billing client. Always allows by default."""

    def __init__(self, balance: int = 50000, plan: str = "pro"):
        self.balance = balance
        self.plan = plan
        # State the rest of BillingProtocol reads/writes. Seeded with one
        # default card and one plan so list_* return something realistic —
        # a mock that returns [] for everything makes tests pass for the
        # wrong reason.
        self.payment_methods: list[dict] = [
            {"id": "pm_mock_1", "brand": "visa", "last4": "4242",
             "exp_month": 12, "exp_year": 2030, "is_default": True}
        ]
        self.payments: list[dict] = []
        self.plans: list[dict] = [
            {"id": "pro", "name": "Pro", "price_cents": 2900, "tokens": 250000},
            {"id": "business", "name": "Business", "price_cents": 9900, "tokens": 1000000},
        ]
        self.auto_topup: dict = {
            "enabled": False,
            "threshold_pct": 10,
            "recharge_tokens": 20000,
            "payment_method_id": "",
        }
        self.billing_profile: dict = {}
        self.subscription_status = "active"
        # Every state-changing call is recorded here so a test can assert
        # what the extension ATTEMPTED, not merely that it did not crash.
        self.calls: list[tuple] = []

    async def check_limits(self) -> LimitsResult:
        return LimitsResult(allowed=True, balance=self.balance, plan=self.plan)

    async def get_subscription(self) -> SubscriptionInfo:
        return SubscriptionInfo(
            plan_id=self.plan,
            plan_name=self.plan.title(),
            status="active",
        )

    async def track_usage(self, meter: str, quantity: int = 1, user=None) -> bool:
        self.balance = max(0, self.balance - quantity)
        return True

    async def get_balance(self) -> BalanceInfo:
        return BalanceInfo(balance=self.balance, plan=self.plan, cap=250000)

    # ── The rest of BillingProtocol ──────────────────────────────────────
    # 5.9.18: this mock implemented 4 of the protocol's 20 methods, so
    # `Context(billing=MockBilling())` failed a type check — including the
    # test-setup example in the i18n guide, which was correct code defeated
    # by an incomplete mock. Money operations record their calls (rather
    # than silently succeeding) so a test can assert WHAT was attempted.

    async def list_payment_providers(
        self,
        *,
        capability: str | None = None,
        include_disabled: bool = False,
        user: Any = None,
    ) -> list:
        from imperal_sdk.types.models import PaymentProviderInfo

        providers = getattr(self, "payment_providers", None)
        if providers is None:
            providers = [
                PaymentProviderInfo(
                    id="stripe",
                    name="Stripe",
                    enabled=True,
                    status="active",
                    flow_type="embedded_intent",
                    capabilities=["saved_methods", "auto_topup", "hosted_checkout", "refunds"],
                    currencies=["usd", "eur"],
                    is_default=True,
                )
            ]
        out = []
        for p in providers:
            item = PaymentProviderInfo.from_dict(p) if isinstance(p, dict) else p
            if not include_disabled and not getattr(item, "enabled", True):
                continue
            if capability and capability not in (getattr(item, "capabilities", None) or []):
                continue
            out.append(item)
        return out

    async def list_payment_methods(self, user: Any = None) -> list:
        return list(self.payment_methods)

    async def list_payments(
        self, user: Any = None, limit: int = 50, offset: int = 0
    ) -> list:
        return list(self.payments)[offset : offset + limit]

    async def create_setup_intent(
        self,
        user: Any = None,
        *,
        provider: str | None = None,
        plan: str | None = None,
        period: str | None = None,
    ) -> SetupIntentResult:
        return SetupIntentResult(
            client_secret="seti_mock_secret",
            publishable_key="pk_test_mock",
            provider=provider or "stripe",
        )

    async def set_default_payment_method(self, pm_id: str, user: Any = None) -> bool:
        for pm in self.payment_methods:
            pm["is_default"] = pm.get("id") == pm_id
        self.calls.append(("set_default_payment_method", pm_id))
        return True

    async def remove_payment_method(self, pm_id: str, user: Any = None) -> bool:
        before = len(self.payment_methods)
        self.payment_methods = [
            pm for pm in self.payment_methods if pm.get("id") != pm_id
        ]
        self.calls.append(("remove_payment_method", pm_id))
        return len(self.payment_methods) < before

    async def checkout(
        self,
        plan: str,
        period: str = "monthly",
        *,
        provider: str | None = None,
        purchase_key: str | None = None,
        idempotency_key: str | None = None,
        user: Any = None,
    ):
        from imperal_sdk.types.models import CheckoutSession

        eff_provider = provider or "stripe"
        self.calls.append(("checkout", plan, period, eff_provider))
        return CheckoutSession(
            provider=eff_provider,
            mode="embedded_intent" if eff_provider == "stripe" else "redirect_url",
            client_secret="cs_mock_checkout" if eff_provider == "stripe" else "",
            publishable_key="pk_test_mock" if eff_provider == "stripe" else "",
            payment_intent_id="pi_mock_checkout",
        )

    async def confirm_checkout(
        self,
        payment_intent_id: str,
        *,
        user: Any = None,
    ) -> dict:
        self.calls.append(("confirm_checkout", payment_intent_id))
        return {"ok": True, "payment_intent_id": payment_intent_id}

    async def change_plan(
        self, plan_id: str, period: str = "monthly", user: Any = None
    ) -> ChangePlanResult:
        self.plan = plan_id
        self.calls.append(("change_plan", plan_id, period))
        return ChangePlanResult(
            action="change_plan",
            plan=plan_id,
            succeeded=True,
        )

    async def topup(
        self,
        tokens: int,
        price_cents: int,
        save_payment_method: bool = True,
        off_session: bool = True,
        user: Any = None,
        *,
        provider: str | None = None,
    ) -> TopupResult:
        self.balance += tokens
        self.calls.append(("topup", tokens, price_cents))
        self.payments.append(
            {"type": "topup", "tokens": tokens, "amount_cents": price_cents,
             "status": "succeeded", "provider": provider or "stripe"}
        )
        return TopupResult(
            payment_intent_id="pi_mock_topup",
            publishable_key="pk_test_mock",
            succeeded=True,
            provider=provider or "stripe",
        )

    async def create_billing_portal_session(self, user: Any = None) -> str:
        return "https://billing.example.test/session/mock"

    async def list_plans(self, user: Any = None) -> list:
        return list(self.plans)

    async def get_auto_topup(self, user: Any = None) -> AutoTopupSettings:
        return AutoTopupSettings(**self.auto_topup)

    async def set_auto_topup(
        self,
        enabled: bool,
        threshold_pct: int = 10,
        recharge_tokens: int = 20000,
        payment_method_id: str = "",
        user: Any = None,
    ) -> bool:
        self.auto_topup = {
            "enabled": enabled,
            "threshold_pct": threshold_pct,
            "recharge_tokens": recharge_tokens,
            "payment_method_id": payment_method_id,
        }
        self.calls.append(("set_auto_topup", enabled))
        return True

    async def cancel_subscription(self, user: Any = None) -> dict:
        self.subscription_status = "cancelling"
        self.calls.append(("cancel_subscription",))
        return {"status": "success", "cancel_at_period_end": True}

    async def resume_subscription(self, user: Any = None) -> dict:
        self.subscription_status = "active"
        self.calls.append(("resume_subscription",))
        return {"status": "success", "cancel_at_period_end": False}

    async def renew_subscription(self, user: Any = None) -> dict:
        self.subscription_status = "active"
        self.calls.append(("renew_subscription",))
        return {"status": "success", "plan_id": self.plan}

    async def update_billing_profile(self, profile: dict, user: Any = None) -> bool:
        self.billing_profile.update(profile)
        self.calls.append(("update_billing_profile", dict(profile)))
        return True

    async def reserve_hold(
        self,
        amount: int,
        hold_key: str,
        *,
        reason: str = "llm",
        ttl_seconds: int = 300,
        app_id: str | None = None,
        turn_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        user: Any = None,
    ) -> dict:
        self.calls.append(("reserve_hold", hold_key, int(amount), reason))
        return {
            "status": "reserved",
            "hold_key": hold_key,
            "amount": int(amount),
            "reason": reason,
            "ttl_seconds": int(ttl_seconds),
        }

    async def settle_hold(
        self,
        hold_key: str,
        actual_amount: int,
        *,
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict:
        self.calls.append(("settle_hold", hold_key, int(actual_amount), reason))
        return {
            "status": "settled",
            "hold_key": hold_key,
            "actual_amount": int(actual_amount),
        }

    async def release_hold(
        self,
        hold_key: str,
        *,
        reason: str = "refund",
    ) -> dict:
        self.calls.append(("release_hold", hold_key, reason))
        return {
            "status": "released",
            "hold_key": hold_key,
            "reason": reason,
        }

    async def expire_holds(self, *, limit: int | None = None) -> dict:
        self.calls.append(("expire_holds", limit))
        return {"status": "ok", "expired": 0}


class MockSkeleton:
    """Mock skeleton client. In-memory sections."""

    def __init__(self):
        self._sections: dict[str, dict] = {}

    async def get(self, section: str) -> dict | None:
        return self._sections.get(section)

    def _seed(self, section: str, data: dict) -> None:
        """Test-only: preload a skeleton section. NOT part of SkeletonProtocol
        (the real client is read-only since v1.6.0; kernel skeleton_save_section
        is the sole writer)."""
        self._sections[section] = data


class MockNotify:
    """Mock notify client. Records sent notifications.

    Both invocation styles — ``await ctx.notify(msg)`` and
    ``await ctx.notify.send(msg)`` — populate ``self.sent`` identically so a
    test asserting against the recorded list is agnostic to the call-style.
    """

    def __init__(self):
        self.sent: list[dict] = []

    async def __call__(self, message: str, **kwargs) -> None:
        channel = kwargs.pop("channel", "in_app")
        self.sent.append({"message": message, "channel": channel, **kwargs})

    async def send(self, message: str, channel: str = "in_app", **kwargs) -> None:
        # Alias — matches NotifyClient.send semantics.
        await self(message, channel=channel, **kwargs)


class MockStorage:
    """Mock storage client. In-memory files."""

    def __init__(self):
        self._files: dict[str, bytes] = {}

    async def upload(
        self, path: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> FileInfo:
        self._files[path] = data
        return FileInfo(path=path, size=len(data), content_type=content_type)

    async def download(self, path: str) -> bytes:
        if path not in self._files:
            raise FileNotFoundError(f"Mock file not found: {path}")
        return self._files[path]

    async def delete(self, path: str) -> bool:
        if path in self._files:
            del self._files[path]
            return True
        return False

    async def list(self, prefix: str = "") -> Page[FileInfo]:
        files = [
            FileInfo(path=p, size=len(d))
            for p, d in self._files.items()
            if p.startswith(prefix)
        ]
        return Page(data=files)


class MockFiles:
    """Mock ``ctx.files``: an in-memory store of one user's files.

    ``ingest`` is content-addressed like the real one (same bytes, same id).
    ``originals`` maps document_id -> (bytes, filename, mime_type).
    """

    def __init__(self):
        self.originals: dict[int, tuple[bytes, str, str]] = {}
        self._by_hash: dict[str, int] = {}
        self._next = 1

    async def ingest(self, content: bytes, filename: str, mime_type: str | None = None) -> dict:
        import hashlib
        h = hashlib.sha256(content).hexdigest()
        did = self._by_hash.get(h)
        status = "cached"
        if did is None:
            did, self._next, status = self._next, self._next + 1, "processed"
            self._by_hash[h] = did
            self.originals[did] = (bytes(content), filename, mime_type or "application/octet-stream")
        _, name, mime = self.originals[did]
        return {"document_id": did, "filename": name, "mime_type": mime,
                "size": len(content), "sha256": h, "status": status}

    def _get(self, document_id: int) -> tuple[bytes, str, str]:
        if document_id not in self.originals:
            raise FileNotFoundError(f"Mock document not found: {document_id}")
        return self.originals[document_id]

    async def read(self, document_id: int, offset: int = 0, limit: int = 40_000) -> dict:
        text = self._get(document_id)[0].decode("utf-8", "replace")
        part = text[offset:offset + limit]
        return {"document_id": document_id, "text": part, "offset": offset, "limit": limit,
                "total_chars": len(text), "truncated": offset + limit < len(text)}

    async def search(self, query: str, k: int = 6) -> list[dict]:
        q = query.lower()
        hits = [{"document_id": d, "filename": n}
                for d, (b, n, _m) in self.originals.items()
                if q in b.decode("utf-8", "replace").lower() or q in n.lower()]
        return hits[:k]

    async def overview(self, document_id: int) -> dict:
        data, name, mime = self._get(document_id)
        return {"document_id": document_id, "filename": name, "mime_type": mime, "size": len(data)}

    async def extract(self, content: bytes, filename: str, view: str = "clean") -> dict:
        return {"filename": filename, "view": view, "text": content.decode("utf-8", "replace")}

    async def fetch_original(self, document_id: int) -> tuple[bytes, str, str]:
        return self._get(document_id)

    async def delete(self, document_id: int) -> bool:
        item = self.originals.pop(document_id, None)
        if item is None:
            return False
        self._by_hash = {h: d for h, d in self._by_hash.items() if d != document_id}
        return True


class MockHTTP:
    """Mock HTTP client. Register responses per URL pattern."""

    def __init__(self):
        self._mocks: list[tuple[str, str, dict, int, dict]] = []

    def mock_get(self, url_pattern: str, response: dict, status: int = 200,
                 headers: dict | None = None) -> None:
        self._mocks.append(("GET", url_pattern, response, status, headers or {}))

    def mock_post(self, url_pattern: str, response: dict, status: int = 200,
                  headers: dict | None = None) -> None:
        self._mocks.append(("POST", url_pattern, response, status, headers or {}))

    async def _find(self, method: str, url: str) -> HTTPResponse:
        for entry in self._mocks:
            m, pattern, resp, status = entry[0], entry[1], entry[2], entry[3]
            hdrs = entry[4] if len(entry) > 4 else {}  # tolerate legacy 4-tuples
            if m == method and pattern in url:
                return HTTPResponse(status_code=status, body=resp, headers=dict(hdrs))
        return HTTPResponse(status_code=404, body={"error": "No mock registered"})

    async def get(self, url: str, **kwargs) -> HTTPResponse:
        return await self._find("GET", url)

    async def post(self, url: str, **kwargs) -> HTTPResponse:
        return await self._find("POST", url)

    async def put(self, url: str, **kwargs) -> HTTPResponse:
        return await self._find("PUT", url)

    async def patch(self, url: str, **kwargs) -> HTTPResponse:
        return await self._find("PATCH", url)

    async def delete(self, url: str, **kwargs) -> HTTPResponse:
        return await self._find("DELETE", url)


class MockConfig:
    """Mock config client. Reads from a nested dict with dot-path support."""

    def __init__(self, data: dict | None = None):
        self._data = data or {}

    def get(self, key: str, default: Any = None) -> Any:
        parts = key.split(".")
        current: Any = self._data
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return default
        return current

    def get_section(self, section: str) -> dict:
        return dict(self._data.get(section, {}))

    def all(self) -> dict:
        return dict(self._data)


class MockExtensions:
    """Mock inter-extension client."""

    def __init__(self):
        self._handlers: dict[str, dict[str, Any]] = {}
        self._emitted: list[dict] = []

    def register(self, app_id: str, method: str, handler: Any) -> None:
        if app_id not in self._handlers:
            self._handlers[app_id] = {}
        self._handlers[app_id][method] = handler

    async def call(self, app_id: str, method: str, **kwargs) -> Any:
        handlers = self._handlers.get(app_id, {})
        handler = handlers.get(method)
        if handler is None:
            raise ExtensionError(app_id, f"Method '{method}' not found")
        # inspect, not asyncio: asyncio.iscoroutinefunction is deprecated since
        # 3.14 and removed in 3.16, and it also misses functools.partial-wrapped
        # coroutines, which inspect unwraps correctly.
        import inspect
        if inspect.iscoroutinefunction(handler):
            return await handler(**kwargs)
        return handler(**kwargs)

    async def emit(self, event_type: str, data: dict) -> None:
        self._emitted.append({"event_type": event_type, "data": data})


def MockContext(
    user_id: str = "test_user",
    email: str = "test@test.com",
    role: str = "user",
    scopes: list[str] | None = None,
    tenant_id: str = "default",
    extension_id: str = "test-ext",
    config: dict | None = None,
    tool_type: str = "tool",
) -> Context:
    """Create a MockContext for testing. Drop-in replacement for Context.

    Args:
        user_id: User ID. Defaults to "test_user".
        email: User email. Defaults to "test@test.com".
        role: User role ("user" or "admin"). Defaults to "user".
        scopes: User scopes. Defaults to ["*"] (all scopes allowed).
        tenant_id: Tenant ID. Defaults to "default".
        extension_id: Extension ID set on _extension_id. Defaults to "test-ext".
        config: Config dict for MockConfig. Supports dot-path access.
        tool_type: Dispatch surface — ``"tool"`` (default) / ``"skeleton"`` /
            ``"panel"`` / ``"chat_fn"``. In v1.6.0 only ``"skeleton"`` may read
            ``ctx.skeleton``; other types raise ``SkeletonAccessForbidden``.
            Pass ``"skeleton"`` in tests that exercise skeleton reads.

    Returns:
        A fully populated Context with all mock clients.
    """
    user = UserContext(
        imperal_id=user_id,
        email=email,
        role=role,
        scopes=scopes if scopes is not None else ["*"],
        tenant_id=tenant_id,
    )
    return Context(
        user=user,
        store=MockStore(),
        ai=MockAI(),
        skeleton=MockSkeleton(),
        billing=MockBilling(),
        notify=MockNotify(),
        storage=MockStorage(),
        files=MockFiles(),
        http=MockHTTP(),
        config=MockConfig(config or {}),
        extensions=MockExtensions(),
        time=TimeContext(
            timezone="UTC",
            now_utc="2026-01-01T00:00:00Z",
            now_local="2026-01-01T00:00:00",
            hour_local=0,
        ),
        _extension_id=extension_id,
        _tool_type=tool_type,
    )
