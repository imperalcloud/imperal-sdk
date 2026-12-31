"""Data types returned by SDK clients.

These are the typed return values from StoreProtocol, AIProtocol,
BillingProtocol, StorageProtocol, and HTTPProtocol.
"""
from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields
from typing import Any, Mapping, TypeVar

_ModelT = TypeVar("_ModelT")


def _from_dict_dataclass(cls: type[_ModelT], data: Mapping[str, Any] | None) -> _ModelT:
    """Forward-compatible dataclass constructor that ignores unknown gateway fields.

    Gateway responses evolve additively (new provider fields, metadata, cursors).
    Unpacking raw JSON via ``cls(**payload)`` crashes older SDK clients with
    ``TypeError`` the moment the gateway adds any field (e.g. ``PaymentMethod.provider``).
    This helper keeps only declared dataclass fields and omits ``None`` values
    for fields that declare a non-``None`` default, preserving defaults safely.
    """
    if not isinstance(data, Mapping):
        return cls()  # type: ignore[call-arg]
    known = {f.name: f for f in fields(cls)}  # type: ignore[arg-type]
    cleaned: dict[str, Any] = {}
    for key, val in data.items():
        fdef = known.get(key)
        if fdef is None:
            continue
        if val is None:
            has_non_none_default = (
                (fdef.default is not MISSING and fdef.default is not None)
                or (fdef.default_factory is not MISSING)
            )
            if has_non_none_default:
                continue
        cleaned[key] = val
    return cls(**cleaned)  # type: ignore[call-arg]


@dataclass
class Document:
    """A document in the extension store.

    Canonical dataclass — the single source of truth for Document shape
    across the SDK. `StoreClient.query/get/query_all/...` all return
    instances of this class.

    Wire contract equivalent: ``imperal_sdk.types.client_contracts.DocumentModel``
    (Pydantic). Field shape + defaults must match — verified by contract test
    ``tests/test_document_contract.py``.
    """
    id: str
    collection: str
    data: dict
    extension_id: str = ""
    tenant_id: str = "default"
    created_at: str = ""
    updated_at: str = ""
    user_id: str = ""
    #: Version marker for compare-and-set (SDK 5.9.20+). Pass it back as
    #: ``if_match`` on update/delete and the write only lands if nobody else
    #: touched the document in between. Empty when the gateway predates ETags.
    etag: str = ""

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default)


@dataclass
class CompletionResult:
    """Result from ctx.ai.complete()."""
    text: str
    model: str = ""
    usage: dict = field(default_factory=dict)
    stop_reason: str = ""


@dataclass
class LimitsResult:
    """Result from ctx.billing.check_limits()."""
    allowed: bool = True
    balance: int = 0
    plan: str = ""
    limits: dict = field(default_factory=dict)
    message: str = ""


@dataclass
class SubscriptionInfo:
    """Result from ctx.billing.get_subscription()."""
    plan_id: str = ""
    plan_name: str = ""
    status: str = ""
    period: str = "monthly"
    current_period_start: str = ""
    current_period_end: str = ""


@dataclass
class BalanceInfo:
    """Result from ctx.billing.get_balance()."""
    balance: int = 0
    plan: str = ""
    cap: int = 0


@dataclass
class FileInfo:
    """Result from ctx.storage.upload() and ctx.storage.list()."""
    path: str
    size: int = 0
    content_type: str = ""
    created_at: str = ""
    url: str = ""


@dataclass
class HTTPResponse:
    """Result from ctx.http.get/post/put/patch/delete()."""
    status_code: int
    body: dict | str | bytes = ""
    headers: dict = field(default_factory=dict)

    def json(self) -> dict | list:
        # Already-parsed JSON (the prod http client parses on content-type: json,
        # so an array endpoint like WP /wp/v2/posts yields a list body).
        if isinstance(self.body, (dict, list)):
            return self.body
        if isinstance(self.body, (str, bytes, bytearray)):
            import json
            return json.loads(self.body)
        raise ValueError(f"Cannot parse {type(self.body).__name__} body as JSON")

    def text(self) -> str:
        if isinstance(self.body, str):
            return self.body
        if isinstance(self.body, bytes):
            return self.body.decode("utf-8")
        import json
        return json.dumps(self.body)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def raise_for_status(self) -> None:
        """Raise an exception if status_code indicates an error (4xx/5xx)."""
        if self.status_code >= 400:
            raise HTTPStatusError(self.status_code, self.body)


class HTTPStatusError(Exception):
    """Raised by HTTPResponse.raise_for_status() on 4xx/5xx."""
    def __init__(self, status_code: int, body=None):
        self.status_code = status_code
        self.body = body or ""
        super().__init__(f"HTTP {status_code}: {str(body)[:200]}")


@dataclass
class PaymentMethod:
    """Result item from ctx.billing.list_payment_methods()."""
    id: str = ""
    type: str = "card"
    brand: str = ""
    last4: str = ""
    exp_month: int = 0
    exp_year: int = 0
    is_default: bool = False
    provider: str = "stripe"
    status: str = "active"
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PaymentMethod":
        return _from_dict_dataclass(cls, data)


@dataclass
class PaymentProviderInfo:
    """Result item from ctx.billing.list_payment_providers() (modular billing)."""
    id: str = ""
    name: str = ""
    kind: str = ""
    enabled: bool = True
    status: str = "active"
    flow_type: str = "embedded_intent"
    capabilities: list[str] | dict[str, Any] = field(default_factory=list)
    currencies: list[str] = field(default_factory=list)
    min_amount_cents: int | None = None
    icon: str | None = None
    badge: str | None = None
    is_default: bool = False
    client_config: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def code(self) -> str:
        """Alias for ``id`` (gateway/UI compatibility)."""
        return self.id

    @property
    def provider_id(self) -> str:
        """Alias for ``id`` (gateway adapter compatibility)."""
        return self.id

    @property
    def label(self) -> str:
        """Alias for ``name`` (live Gateway compatibility)."""
        return self.name

    @property
    def flow(self) -> str:
        """Alias for ``flow_type`` (live Gateway compatibility)."""
        return self.flow_type

    def supports(self, capability: str) -> bool:
        """Return True if the provider advertises ``capability`` (list or dict form)."""
        if isinstance(self.capabilities, Mapping):
            return bool(self.capabilities.get(capability))
        return capability in self.capabilities

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PaymentProviderInfo":
        if isinstance(data, Mapping):
            normalized = dict(data)
            if not normalized.get("id"):
                alias_id = normalized.get("code") or normalized.get("provider_id")
                if alias_id:
                    normalized["id"] = str(alias_id)
            if not normalized.get("name") and normalized.get("label"):
                normalized["name"] = str(normalized["label"])
            if not normalized.get("flow_type") and normalized.get("flow"):
                normalized["flow_type"] = str(normalized["flow"])
            if "status" not in normalized and "enabled" in normalized:
                normalized["status"] = "active" if normalized["enabled"] else "disabled"
            caps = normalized.get("capabilities")
            if caps is None:
                normalized["capabilities"] = []
            if not normalized.get("currencies") and isinstance(caps, Mapping):
                cap_currencies = caps.get("currencies")
                if isinstance(cap_currencies, list):
                    normalized["currencies"] = list(cap_currencies)
            if normalized.get("client_config") is None:
                normalized["client_config"] = {}
            normalized["is_default"] = bool(normalized.get("is_default", False))
            return _from_dict_dataclass(cls, normalized)
        return _from_dict_dataclass(cls, data)


@dataclass
class CheckoutSession:
    """Unified checkout result from ctx.billing.checkout() across modular payment providers."""
    provider: str = "stripe"
    mode: str = "embedded_intent"
    client_secret: str = ""
    publishable_key: str = ""
    redirect_url: str = ""
    crypto_address: str = ""
    crypto_amount: str = ""
    crypto_currency: str = ""
    payment_intent_id: str = ""
    expires_at: str | None = None
    succeeded: bool = False
    requires_action: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "CheckoutSession":
        return _from_dict_dataclass(cls, data)


@dataclass
class SetupIntentResult:
    """Result from ctx.billing.create_setup_intent() — drives an add-payment-method flow."""
    client_secret: str = ""
    publishable_key: str = ""
    provider: str = "stripe"
    redirect_url: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "SetupIntentResult":
        return _from_dict_dataclass(cls, data)


@dataclass
class ChangePlanResult:
    """Result from ctx.billing.change_plan()."""
    action: str = ""
    plan: str = ""
    succeeded: bool = False
    requires_action: bool = False
    client_secret: str = ""
    effective_at: str = ""
    pending: bool = False
    provider: str = ""
    redirect_url: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "ChangePlanResult":
        return _from_dict_dataclass(cls, data)


@dataclass
class TopupResult:
    """Result from ctx.billing.topup() — drives a Payment Element or provider redirect."""
    client_secret: str = ""
    payment_intent_id: str = ""
    publishable_key: str = ""
    succeeded: bool = False
    requires_action: bool = False
    provider: str = "stripe"
    redirect_url: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "TopupResult":
        return _from_dict_dataclass(cls, data)


@dataclass
class PaymentRecord:
    """Result item from ctx.billing.list_payments()."""
    payment_intent_id: str = ""
    amount_cents: int = 0
    currency: str = "usd"
    tokens: int = 0
    status: str = ""
    type: str = ""
    created_at: str | None = None
    completed_at: str | None = None
    receipt_url: str = ""
    provider: str = "stripe"
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PaymentRecord":
        return _from_dict_dataclass(cls, data)


@dataclass
class PlanInfo:
    """Result item from ctx.billing.list_plans() — the public plan catalog."""
    id: str = ""
    name: str = ""
    price: float = 0.0
    interval: str = "monthly"
    features: dict = field(default_factory=dict)
    limits: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PlanInfo":
        return _from_dict_dataclass(cls, data)


@dataclass
class AutoTopupSettings:
    """Result from ctx.billing.get_auto_topup() — auto-recharge configuration."""
    enabled: bool = False
    threshold_pct: int = 10
    recharge_tokens: int = 20000
    recharge_cents: int = 2000
    payment_method_id: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "AutoTopupSettings":
        return _from_dict_dataclass(cls, data)
