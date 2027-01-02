# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
from __future__ import annotations
import logging
from dataclasses import dataclass
from typing import Any
from imperal_sdk._gateway import GatewayClient

from imperal_sdk.types.models import (
    BalanceInfo, CheckoutSession, PaymentMethod, PaymentProviderInfo,
    SetupIntentResult, ChangePlanResult, TopupResult, PaymentRecord,
    PlanInfo, AutoTopupSettings,
)

log = logging.getLogger(__name__)


@dataclass
class LimitsResult:
    plan: str
    usage: dict[str, int]
    limits: dict[str, int]
    exceeded: list[str]

    def is_exceeded(self, meter: str) -> bool:
        return meter in self.exceeded

    @property
    def any_exceeded(self) -> bool:
        return bool(self.exceeded)


@dataclass
class SubscriptionInfo:
    plan: str
    status: str
    started_at: str | None = None
    expires_at: str | None = None
    cancel_at_period_end: bool = False
    # HOW this subscription settles, decided by the gateway — never by a client
    # (added 2026-08-13, contract: auth-gw app/billing/billing_mode.py).
    #   'card'   — the saved card is charged on renewal (default)
    #   'manual' — settled off-Stripe (invoice/bank transfer): never auto-charged
    #   'free'   — comped access: never charged
    # `card_required` is the ONE predicate any card gate may consult: true only
    # when money will really be taken. Extensions that re-derived this from plan
    # names is exactly how contract customers got stuck on an add-card screen.
    # Defaults keep older gateways (which omit these fields) behaving as before.
    billing_mode: str = "card"
    card_required: bool = False
    contract_amount_cents: int | None = None
    billing_note: str | None = None

    @property
    def settles_off_stripe(self) -> bool:
        """True when no card is involved at all (invoice/contract or comped)."""
        return self.billing_mode in ("manual", "free")


class BillingClient(GatewayClient):
    """Billing client for extensions backed by canonical GatewayClient.

    When initialized with service_token (kernel context), uses internal
    endpoints with X-Service-Token (+ X-Acting-User). When initialized with
    auth_token (user JWT from Panel), uses public endpoints with Bearer auth.
    """

    def __init__(
        self, gateway_url: str, auth_token: str = "",
        service_token: str = "", user_id: str = "",
        extension_id: str = "", tenant_id: str = "default",
    ):
        super().__init__(
            gateway_url=gateway_url,
            service_token=service_token,
            user_id=user_id,
            extension_id=extension_id,
            tenant_id=tenant_id,
            auth_token=auth_token,
        )

    def _uid(self, user: Any = None) -> str:
        if self._user_id:
            return self._user_id
        if user is None:
            return ""
        if isinstance(user, str):
            return user.strip()
        return str(getattr(user, "imperal_id", "") or getattr(user, "id", "") or "")

    async def check_limits(self, user: Any = None) -> LimitsResult:
        uid = self._uid(user)
        try:
            path = (
                f"/v1/billing/internal/user-limits/{uid}"
                if (self._service_token and uid)
                else "/v1/billing/usage"
            )
            resp = await self._request_raw("GET", path, timeout=10, acting_user=uid)
            resp.raise_for_status()
            data = resp.json()
            return LimitsResult(
                plan=data.get("plan", "free"),
                usage=data.get("usage", {}),
                limits=data.get("limits", {}),
                exceeded=data.get("exceeded", []),
            )
        except Exception as e:
            log.warning("Billing check_limits failed: %s", e)
            return LimitsResult(plan="unknown", usage={}, limits={}, exceeded=[])

    async def get_subscription(self, user: Any = None) -> SubscriptionInfo:
        uid = self._uid(user)
        try:
            path = (
                f"/v1/billing/internal/subscription/{uid}"
                if (self._service_token and uid)
                else "/v1/billing/subscription"
            )
            resp = await self._request_raw("GET", path, timeout=10, acting_user=uid)
            resp.raise_for_status()
            data = resp.json()
            return SubscriptionInfo(
                plan=data.get("plan", "free"),
                status=data.get("status", "unknown"),
                started_at=data.get("started_at"),
                expires_at=data.get("expires_at"),
                cancel_at_period_end=bool(data.get("cancel_at_period_end", False)),
                # Settlement facts, straight from the gateway. Absent on an
                # older gateway -> the defaults reproduce today's behaviour.
                billing_mode=(data.get("billing_mode") or "card"),
                card_required=bool(data.get("card_required", False)),
                contract_amount_cents=data.get("contract_amount_cents"),
                billing_note=data.get("billing_note"),
            )
        except Exception as e:
            log.warning("Billing get_subscription failed: %s", e)
            return SubscriptionInfo(plan="unknown", status="unavailable")

    async def track_usage(self, meter: str, quantity: int = 1, user: Any = None) -> bool:
        """Track usage for a given meter. Returns True on success.

        Requires service_token — usage tracking is a server-to-server operation.
        The gateway endpoint is POST /v1/billing/internal/usage/track (service
        token required). There is no public user-facing track endpoint; calling
        without a service token logs a warning and returns False.
        """
        uid = self._uid(user)
        if not self._service_token:
            log.warning(
                "Billing track_usage requires a service token; "
                "no-token path is not supported (no public track endpoint). "
                "Returning False without attempting the request."
            )
            return False
        try:
            payload: dict = {"meter": meter, "quantity": quantity}
            if uid:
                payload["user_id"] = uid
                payload["tenant_id"] = "default"
            resp = await self._request_raw(
                "POST",
                "/v1/billing/internal/usage/track",
                json=payload,
                timeout=10,
                acting_user=uid,
                idempotent=False,
            )
            return resp.status_code == 200
        except Exception as e:
            log.warning("Billing track_usage failed: %s", e)
            return False

    async def get_balance(self, user: Any = None) -> BalanceInfo:
        """Get current token balance and plan cap."""
        uid = self._uid(user)
        try:
            path = (
                f"/v1/billing/internal/balance/{uid}"
                if (self._service_token and uid)
                else "/v1/billing/balance"
            )
            resp = await self._request_raw("GET", path, timeout=10, acting_user=uid)
            resp.raise_for_status()
            data = resp.json()
            return BalanceInfo(
                balance=data.get("balance", 0),
                plan=data.get("plan", ""),
                cap=data.get("cap", 0),
            )
        except Exception as e:
            log.warning("Billing get_balance failed: %s", e)
            return BalanceInfo(balance=0, plan="unknown", cap=0)

    # ─── Payment methods + plan changes + top-up + payment history ──────── #

    async def list_payment_providers(
        self,
        *,
        capability: str | None = None,
        include_disabled: bool = False,
        user: Any = None,
    ) -> list[PaymentProviderInfo]:
        """List configured modular payment providers (Stripe, PayPal, Cryptomus, ...).

        Calls ``GET /v1/billing/payment-providers``. Safe-degrades to ``[]`` on
        older gateways or transient errors.
        """
        try:
            params: dict[str, Any] = {}
            if capability:
                params["capability"] = capability
            if include_disabled:
                params["include_disabled"] = True
            resp = await self._request_raw(
                "GET",
                "/v1/billing/payment-providers",
                params=params or None,
                timeout=10,
                acting_user=self._uid(user),
            )
            resp.raise_for_status()
            payload = resp.json()
            default_provider = (
                payload.get("default_provider") if isinstance(payload, dict) else None
            )
            items = payload.get("providers", []) if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                return []
            providers: list[PaymentProviderInfo] = []
            for p in items:
                if not isinstance(p, dict):
                    continue
                if default_provider and "is_default" not in p:
                    p = {**p, "is_default": (p.get("id") or p.get("code")) == default_provider}
                providers.append(PaymentProviderInfo.from_dict(p))
            return providers
        except Exception as e:
            log.warning("Billing list_payment_providers failed: %s", e)
            return []

    async def list_payment_methods(self, user: Any = None) -> list[PaymentMethod]:
        uid = self._uid(user)
        try:
            path = (
                f"/v1/billing/internal/payment-methods/{uid}"
                if (self._service_token and uid)
                else "/v1/billing/payment-methods"
            )
            resp = await self._request_raw("GET", path, timeout=10, acting_user=uid)
            resp.raise_for_status()
            payload = resp.json()
            items = payload.get("payment_methods", []) if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                return []
            return [PaymentMethod.from_dict(m) for m in items if isinstance(m, dict)]
        except Exception as e:
            log.warning("Billing list_payment_methods failed: %s", e)
            return []

    async def list_payments(self, user: Any = None, limit: int = 50, offset: int = 0) -> list[PaymentRecord]:
        uid = self._uid(user)
        try:
            path = (
                f"/v1/billing/internal/payments/{uid}"
                if (self._service_token and uid)
                else "/v1/billing/payments"
            )
            resp = await self._request_raw(
                "GET",
                path,
                params={"limit": limit, "offset": offset},
                timeout=15,
                acting_user=uid,
            )
            resp.raise_for_status()
            payload = resp.json()
            items = payload.get("payments", []) if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                return []
            return [PaymentRecord.from_dict(p) for p in items if isinstance(p, dict)]
        except Exception as e:
            log.warning("Billing list_payments failed: %s", e)
            return []

    async def create_setup_intent(
        self,
        user: Any = None,
        *,
        provider: str | None = None,
        plan: str | None = None,
        period: str | None = None,
    ) -> SetupIntentResult:
        """Add-payment-method SetupIntent. Surfaces errors (the ext needs the client secret)."""
        params: dict[str, Any] = {}
        if provider:
            params["provider"] = provider
        if plan:
            params["plan"] = plan
        if period:
            params["period"] = period
        resp = await self._request_raw(
            "POST",
            "/v1/billing/payment-methods/setup",
            params=params or None,
            timeout=10,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return SetupIntentResult.from_dict(resp.json())

    async def set_default_payment_method(self, pm_id: str, user: Any = None) -> bool:
        resp = await self._request_raw(
            "PUT",
            f"/v1/billing/payment-methods/{pm_id}/default",
            timeout=10,
            acting_user=self._uid(user),
        )
        resp.raise_for_status()
        return True

    async def remove_payment_method(self, pm_id: str, user: Any = None) -> bool:
        resp = await self._request_raw(
            "DELETE",
            f"/v1/billing/payment-methods/{pm_id}",
            timeout=10,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return True

    async def checkout(
        self,
        plan: str,
        period: str = "monthly",
        *,
        provider: str | None = None,
        purchase_key: str | None = None,
        idempotency_key: str | None = None,
        user: Any = None,
    ) -> CheckoutSession:
        """Start a modular checkout session across configured payment providers.

        Calls ``POST /v1/billing/checkout`` and returns a unified
        :class:`CheckoutSession` (``mode`` = ``embedded_intent`` |
        ``redirect_url`` | ``crypto_address``). Surfaces errors.
        """
        body: dict[str, Any] = {"plan": plan, "period": period}
        if provider:
            body["provider"] = provider
        if purchase_key:
            body["purchase_key"] = purchase_key
        extra_headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        resp = await self._request_raw(
            "POST",
            "/v1/billing/checkout",
            json=body,
            timeout=15,
            extra_headers=extra_headers,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return CheckoutSession.from_dict(resp.json())

    async def confirm_checkout(
        self,
        payment_intent_id: str,
        *,
        user: Any = None,
    ) -> dict[str, Any]:
        """Confirm a completed checkout payment intent via ``POST /v1/billing/checkout/confirm``."""
        resp = await self._request_raw(
            "POST",
            "/v1/billing/checkout/confirm",
            json={"payment_intent_id": payment_intent_id},
            timeout=15,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def change_plan(self, plan_id: str, period: str = "monthly", user: Any = None) -> ChangePlanResult:
        """Upgrade (prorated, immediate) / downgrade (scheduled). Surfaces errors."""
        resp = await self._request_raw(
            "POST",
            "/v1/billing/change-plan",
            json={"plan_id": plan_id, "period": period},
            timeout=15,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return ChangePlanResult.from_dict(resp.json())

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
        """Token top-up PaymentIntent. Surfaces errors.

        With ``off_session=True`` (default) the gateway attempts an immediate
        off-session charge against the saved card and returns ``succeeded`` /
        ``requires_action``. The Element path (``off_session=False``) returns
        the ``client_secret`` instead.
        """
        body: dict[str, Any] = {
            "tokens": tokens,
            "price_cents": price_cents,
            "save_payment_method": save_payment_method,
            "off_session": off_session,
        }
        if provider:
            body["provider"] = provider
        resp = await self._request_raw(
            "POST",
            "/v1/billing/topup",
            json=body,
            timeout=15,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return TopupResult.from_dict(resp.json())

    async def create_billing_portal_session(self, user: Any = None) -> str:
        """Create a Stripe Customer Portal session and return its hosted URL.
        Surfaces errors (the ext needs the URL)."""
        resp = await self._request_raw(
            "POST",
            "/v1/billing/portal",
            timeout=10,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json().get("url", "")

    async def list_plans(self, user: Any = None) -> list[PlanInfo]:
        """Public plan catalog. Safe-degrades to []."""
        try:
            resp = await self._request_raw(
                "GET", "/v1/billing/plans", timeout=10, acting_user=self._uid(user),
            )
            resp.raise_for_status()
            payload = resp.json()
            items = payload.get("plans", []) if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                return []
            return [PlanInfo.from_dict(p) for p in items if isinstance(p, dict)]
        except Exception as e:
            log.warning("Billing list_plans failed: %s", e)
            return []

    async def get_auto_topup(self, user: Any = None) -> AutoTopupSettings:
        """Safe-degrades to disabled defaults."""
        try:
            resp = await self._request_raw(
                "GET", "/v1/billing/auto-topup", timeout=10, acting_user=self._uid(user),
            )
            resp.raise_for_status()
            return AutoTopupSettings.from_dict(resp.json())
        except Exception as e:
            log.warning("Billing get_auto_topup failed: %s", e)
            return AutoTopupSettings()

    async def set_auto_topup(self, enabled: bool, threshold_pct: int = 10,
                             recharge_tokens: int = 20000, payment_method_id: str = "",
                             user: Any = None) -> bool:
        """Surfaces errors."""
        resp = await self._request_raw(
            "PUT",
            "/v1/billing/auto-topup",
            json={
                "enabled": enabled,
                "threshold_pct": threshold_pct,
                "recharge_tokens": recharge_tokens,
                "payment_method_id": payment_method_id,
            },
            timeout=10,
            acting_user=self._uid(user),
        )
        resp.raise_for_status()
        return True

    async def cancel_subscription(self, user: Any = None) -> dict:
        """Cancel at period end. Surfaces errors. Returns the gateway result dict."""
        resp = await self._request_raw(
            "POST",
            "/v1/billing/cancel",
            timeout=15,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def resume_subscription(self, user: Any = None) -> dict:
        """Undo a pending cancel-at-period-end. Surfaces errors. Returns the
        gateway result dict ({status, plan, expires_at, cancel_at_period_end})."""
        resp = await self._request_raw(
            "POST",
            "/v1/billing/resume",
            timeout=15,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def renew_subscription(self, user: Any = None) -> dict:
        """Renew an EXPIRED subscription for the same plan — charges the saved
        default card for one fresh period and restores access immediately.
        Surfaces errors (402 no-card / SCA, 409 not-expired). Returns the
        gateway result dict ({status, plan, expires_at, payment_intent_id})."""
        resp = await self._request_raw(
            "POST",
            "/v1/billing/renew",
            timeout=20,
            acting_user=self._uid(user),
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def update_billing_profile(self, profile: dict, user: Any = None) -> bool:
        """Surfaces errors. profile keys: name/company/vat/country."""
        resp = await self._request_raw(
            "PUT",
            "/v1/billing/profile",
            json=profile,
            timeout=10,
            acting_user=self._uid(user),
        )
        resp.raise_for_status()
        return True

    # -- Credit holds (two-phase wallet reserve / settle / release / expire) --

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
        """Reserve a credit hold on the user's wallet (``POST /v1/internal/billing/wallet/hold/reserve``)."""
        uid = self._uid(user)
        if not uid:
            raise ValueError("reserve_hold() requires a user_id (pass user=... or bind user_id on BillingClient)")
        key = (hold_key or "").strip()
        if not key:
            raise ValueError("reserve_hold() requires a non-empty hold_key")
        payload: dict[str, Any] = {
            "user_id": uid,
            "amount": int(amount),
            "hold_key": key,
            "reason": reason,
            "ttl_seconds": int(ttl_seconds),
        }
        if app_id is not None:
            payload["app_id"] = app_id
        if turn_id is not None:
            payload["turn_id"] = turn_id
        if metadata is not None:
            payload["metadata"] = metadata
        resp = await self._request_raw(
            "POST",
            "/v1/internal/billing/wallet/hold/reserve",
            json=payload,
            timeout=15,
            acting_user=uid,
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def settle_hold(
        self,
        hold_key: str,
        actual_amount: int,
        *,
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict:
        """Settle a previously reserved wallet credit hold (``POST /v1/internal/billing/wallet/hold/settle``)."""
        key = (hold_key or "").strip()
        if not key:
            raise ValueError("settle_hold() requires a non-empty hold_key")
        payload: dict[str, Any] = {
            "hold_key": key,
            "actual_amount": int(actual_amount),
        }
        if reason is not None:
            payload["reason"] = reason
        if metadata is not None:
            payload["metadata"] = metadata
        resp = await self._request_raw(
            "POST",
            "/v1/internal/billing/wallet/hold/settle",
            json=payload,
            timeout=15,
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def release_hold(
        self,
        hold_key: str,
        *,
        reason: str = "refund",
    ) -> dict:
        """Release/refund an unsettled wallet credit hold (``POST /v1/internal/billing/wallet/hold/release``)."""
        key = (hold_key or "").strip()
        if not key:
            raise ValueError("release_hold() requires a non-empty hold_key")
        resp = await self._request_raw(
            "POST",
            "/v1/internal/billing/wallet/hold/release",
            json={"hold_key": key, "reason": reason},
            timeout=15,
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def expire_holds(self, *, limit: int | None = None) -> dict:
        """Expire stale wallet credit holds past their TTL (``POST /v1/internal/billing/wallet/hold/expire``)."""
        params = {"limit": int(limit)} if limit is not None else None
        resp = await self._request_raw(
            "POST",
            "/v1/internal/billing/wallet/hold/expire",
            params=params,
            timeout=15,
            idempotent=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}
