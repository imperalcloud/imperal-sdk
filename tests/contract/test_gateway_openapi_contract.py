"""CI contract gate: every gateway HTTP call in imperal-sdk must exist in the
auth-gateway FastAPI OpenAPI snapshot with a matching HTTP method (and key JSON
request-body fields must match the gateway Pydantic schema).

Regenerate contracts/gateway-openapi-routes.json whenever auth-gateway routes
change (source: imperal-auth-gateway/contracts/gateway-openapi.json exported by
scripts/export_openapi_contract.py).
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

SDK_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = SDK_ROOT / "src" / "imperal_sdk"
SNAPSHOT_PATH = SDK_ROOT / "contracts" / "gateway-openapi-routes.json"

# CLI commands that target the Extension Registry (IMPERAL_REGISTRY_URL), not auth-gateway.
NON_GATEWAY_ENDPOINTS: set[tuple[str, str, str]] = {
    ("cli/main.py", "GET", "/v1/apps/{var}"),
    ("cli/main.py", "PUT", "/v1/apps/{var}/tools"),
    ("cli/main.py", "PUT", "/v1/apps/{var}/settings"),
}


def _load_snapshot() -> dict:
    assert SNAPSHOT_PATH.exists(), f"Missing gateway OpenAPI snapshot: {SNAPSHOT_PATH}"
    return json.loads(SNAPSHOT_PATH.read_text("utf-8"))


def _route_to_regex(tmpl: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[^}]+\})", tmpl)
    out = ["^"]
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            out.append(".+" if ":path" in part else "[^/]+")
        else:
            out.append(re.escape(part))
    out.append("$")
    return re.compile("".join(out))


def _extract_path_template(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        s = node.value
    elif isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("{var}")
        s = "".join(parts)
    else:
        return None
    m = re.search(r"((?:/api)?/v1/[A-Za-z0-9_.\-/{}:]+)", s)
    if not m:
        return None
    p = m.group(1).split("?", 1)[0].rstrip("/")
    return p


def _collect_sdk_http_calls() -> list[tuple[str, int, str, str]]:
    calls: list[tuple[str, int, str, str]] = []
    for py in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py.read_text("utf-8"), filename=str(py))
        rel = str(py.relative_to(SRC_ROOT))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            method: str | None = None
            url_arg: ast.AST | None = None
            fn = node.func
            attr = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if attr in {"get", "post", "put", "patch", "delete", "head", "options"} and node.args:
                method = attr.upper()
                url_arg = node.args[0]
            elif attr in {"_call", "_call_conditional", "_request_raw", "request", "pop_headers"} and len(node.args) >= 2:
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    method = node.args[0].value.upper()
                    url_arg = node.args[1]
            elif attr == "_stream_sse" and node.args:
                method = "GET"
                url_arg = node.args[0]
            if url_arg is None:
                for kw in node.keywords:
                    if kw.arg in {"url", "path"}:
                        url_arg = kw.value
                    if kw.arg == "method" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        method = kw.value.value.upper()
            if url_arg is not None:
                tmpl = _extract_path_template(url_arg)
                if tmpl:
                    calls.append((rel, node.lineno, method or "?", tmpl))
    return calls


def test_sdk_gateway_routes_and_methods_match_openapi_snapshot():
    snap = _load_snapshot()
    routes: dict[str, dict] = snap["routes"]
    assert len(routes) >= 400, "Gateway OpenAPI snapshot looks unexpectedly small"

    compiled = [(p, _route_to_regex(p), set(methods.keys())) for p, methods in sorted(routes.items())]
    calls = _collect_sdk_http_calls()
    assert len(calls) >= 60, f"Expected >= 60 SDK HTTP calls, found {len(calls)}"

    violations: list[str] = []
    for rel, lineno, method, tmpl in calls:
        if (rel, method, tmpl) in NON_GATEWAY_ENDPOINTS:
            continue
        sample = re.sub(r"\{[^}]+\}", "SEG", tmpl)
        matched = [(p, ms) for p, rx, ms in compiled if rx.match(sample)]
        if not matched:
            violations.append(f"{rel}:{lineno}: {method} {tmpl} -> NOT FOUND in gateway OpenAPI")
        elif method != "?" and not any(method in ms for _, ms in matched):
            allowed = sorted(set().union(*(ms for _, ms in matched)))
            violations.append(
                f"{rel}:{lineno}: {method} {tmpl} -> HTTP 405 (gateway allows {allowed})"
            )

    assert not violations, "SDK <-> auth-gateway OpenAPI contract drift:\n" + "\n".join(violations)


def test_sdk_key_request_body_fields_match_gateway_openapi_schema():
    """Verify critical JSON payload schemas used by SDK match gateway Pydantic models."""
    snap = _load_snapshot()
    routes = snap["routes"]

    expected_subsets = [
        ("/v1/billing/internal/usage/track", "POST", {"meter", "quantity", "user_id", "tenant_id"}),
        ("/v1/billing/change-plan", "POST", {"plan_id", "period"}),
        ("/v1/billing/topup", "POST", {"tokens", "price_cents", "save_payment_method", "off_session"}),
        ("/v1/internal/notify", "POST", {"user_id", "message", "extension_id"}),
        ("/api/v1/signals/emit", "POST", {"key", "value"}),
        ("/v1/auth/login/recovery/send", "POST", {"approval_token"}),
        ("/v1/auth/login/recovery/verify", "POST", {"approval_token", "code"}),
        ("/v1/shares", "POST", {"resource_type", "resource_id", "grantee_kind", "grantee_id", "right"}),
        ("/v1/presence/heartbeat", "POST", {"resource_type", "resource_id"}),
        ("/v1/conversations/{conversation_id}/steer", "POST", {"text"}),
        ("/v1/conversations/{conversation_id}/control", "POST", {"action"}),
    ]
    for path, method, fields in expected_subsets:
        assert path in routes, f"Missing route {path} in gateway OpenAPI snapshot"
        assert method in routes[path], f"Missing method {method} on {path}"
        body = routes[path][method].get("body")
        assert body is not None, f"{method} {path} has no JSON body schema in snapshot"
        props = set(body["properties"])
        missing = fields - props
        assert not missing, f"{method} {path} missing expected schema properties: {sorted(missing)}"


def test_gateway_openapi_snapshot_includes_v621_and_response_schemas():
    """Verify synced gateway snapshot covers progressive streaming, billing policy, and response schemas."""
    snap = _load_snapshot()
    routes = snap["routes"]

    # Progressive NDJSON batch stream & internal billing control routes
    for path, method, required_body in [
        ("/v1/extensions/{app_id}/batch/stream", "POST", {"calls", "user_id"}),
        ("/v1/internal/billing/plans", "POST", {"name", "price", "interval"}),
        ("/v1/internal/billing/policy", "PUT", {"requires_plan", "starter_grant_tokens"}),
        ("/v1/internal/billing/wallet/hold/reserve", "POST", {"user_id", "amount", "hold_key", "reason", "ttl_seconds"}),
        ("/v1/internal/billing/wallet/hold/settle", "POST", {"hold_key", "actual_amount", "reason", "metadata"}),
        ("/v1/internal/billing/wallet/hold/release", "POST", {"hold_key", "reason"}),
        ("/v1/internal/chat/inject", "POST", {"ext_id", "user_id", "text", "msg_type"}),
    ]:
        assert path in routes, f"Missing route {path} in gateway OpenAPI snapshot"
        assert method in routes[path], f"Missing method {method} on {path}"
        props = set(routes[path][method]["body"]["properties"])
        missing = required_body - props
        assert not missing, f"{method} {path} missing expected body fields: {sorted(missing)}"

    # Key response schemas must be captured and match expected fields
    expected_responses = [
        ("/v1/auth/login", "POST", {"access_token", "refresh_token", "token_type"}),
        ("/v1/auth/token", "POST", {"access_token", "refresh_token", "token_type"}),
        ("/v1/auth/handoff/redeem", "POST", {"access_token", "imperal_id", "email"}),
        ("/v1/agencies/{agency_id}", "GET", {"agency_id", "display_name"}),
        ("/v1/extensions/{ext_id}/view-spec", "GET", {"app_id", "etag", "has_view_spec", "ui_mode", "slots", "views"}),
    ]
    for path, method, resp_fields in expected_responses:
        if path not in routes or method not in routes[path]:
            continue
        resp = routes[path][method].get("response")
        assert resp is not None, f"{method} {path} missing response schema in snapshot"
        missing = resp_fields - set(resp["properties"])
        assert not missing, f"{method} {path} missing response fields: {sorted(missing)}"


def test_all_gateway_clients_share_canonical_headers_and_system_user_guard():
    """P1-8 & P2-1 contract gate: every consolidated gateway client inherits GatewayClient
    and produces identical canonical X-Service-Token / X-Acting-User / X-Extension-ID /
    X-Tenant-ID headers without leaking __system__ or legacy Bearer tokens."""
    from imperal_sdk._gateway import GatewayClient
    from imperal_sdk.ai.client import AIClient
    from imperal_sdk.apps.client import AppsClient
    from imperal_sdk.billing.client import BillingClient
    from imperal_sdk.cache.client import CacheClient
    from imperal_sdk.collab.client import CollabClient
    from imperal_sdk.conversations.client import ConversationsClient
    from imperal_sdk.notify.client import NotifyClient
    from imperal_sdk.rbac.client import RBACClient
    from imperal_sdk.realtime.client import RealtimeClient
    from imperal_sdk.signals.client import SignalsClient
    from imperal_sdk.skeleton.client import SkeletonClient
    from imperal_sdk.storage.client import StorageClient
    from imperal_sdk.store.client import StoreClient
    from imperal_sdk.users.client import UsersClient

    standard_clients = [
        AppsClient,
        BillingClient,
        CollabClient,
        ConversationsClient,
        NotifyClient,
        RBACClient,
        RealtimeClient,
        SignalsClient,
        SkeletonClient,
        StorageClient,
        StoreClient,
        UsersClient,
    ]
    for cls in standard_clients:
        assert issubclass(cls, GatewayClient), f"{cls.__name__} must inherit GatewayClient"
        c = cls(
            gateway_url="http://gw.internal",
            service_token="svc-tok",
            user_id="imp_u_alice",
            extension_id="ext-demo",
            tenant_id="tenant-1",
        )
        hdrs = c._headers()
        assert hdrs.get("X-Service-Token") == "svc-tok", f"{cls.__name__} missing X-Service-Token"
        assert hdrs.get("X-Acting-User") == "imp_u_alice", f"{cls.__name__} missing X-Acting-User"
        assert hdrs.get("X-Extension-ID") == "ext-demo", f"{cls.__name__} missing X-Extension-ID"
        assert hdrs.get("X-Tenant-ID") == "tenant-1", f"{cls.__name__} missing X-Tenant-ID"
        assert "Authorization" not in hdrs, f"{cls.__name__} must not send Bearer when service_token is set"

        # System pseudo-identity must never be forwarded as X-Acting-User
        sys_c = c.for_user("__system__")
        assert "X-Acting-User" not in sys_c._headers(), f"{cls.__name__} leaked __system__ as X-Acting-User"

        # Rebinding for_user must not mutate the original client
        bob = c.for_user("imp_u_bob")
        assert bob._headers().get("X-Acting-User") == "imp_u_bob"
        assert c._headers().get("X-Acting-User") == "imp_u_alice"

    # AIClient & CacheClient use custom constructor signatures but still inherit GatewayClient
    assert issubclass(AIClient, GatewayClient)
    ai = AIClient(
        gateway_url="http://gw.internal",
        service_token="svc-tok",
        extension_id="ext-demo",
        acting_user="imp_u_alice",
    )
    ai_hdrs = ai._headers()
    assert ai_hdrs["X-Service-Token"] == "svc-tok"
    assert ai_hdrs["X-Acting-User"] == "imp_u_alice"
    assert ai_hdrs["X-Extension-ID"] == "ext-demo"
    assert "X-Acting-User" not in ai.for_user("__system__")._headers()

    assert issubclass(CacheClient, GatewayClient)
    cache = CacheClient(
        app_id="ext-demo",
        user_id="imp_u_alice",
        gw_url="http://gw.internal",
        service_token="svc-tok",
        call_token="call-tok",
    )
    cache_hdrs = cache._headers()
    assert cache_hdrs["X-Service-Token"] == "svc-tok"
    assert cache_hdrs["Authorization"] == "ImperalCallToken call-tok"
    assert cache_hdrs["X-Acting-User"] == "imp_u_alice"
    assert cache_hdrs["X-Extension-ID"] == "ext-demo"


def test_sdk_query_parameters_match_gateway_openapi_snapshot():
    """Verify query-parameter contracts used by key SDK routes exist in gateway OpenAPI."""
    snap = _load_snapshot()
    routes = snap["routes"]

    expected_queries = [
        ("/v1/actions", "GET", {"app_id", "status", "page", "per_page"}),
        ("/v1/conversations", "GET", {"limit", "include_archived", "project_id", "owner_id"}),
        ("/v1/conversations/{conversation_id}/messages", "GET", {"limit", "before_seq", "after_seq", "owner_id"}),
        ("/v1/internal/store/{collection}/all", "GET", {"extension_id", "tenant_id", "limit"}),
        ("/v1/internal/store/{collection}/list_users", "GET", {"extension_id", "tenant_id", "cursor", "limit"}),
        ("/v1/internal/store/{collection}/{doc_id}", "GET", {"extension_id", "tenant_id"}),
        ("/v1/internal/store/{collection}/{doc_id}", "DELETE", {"extension_id", "tenant_id", "user_id", "if_match"}),
        ("/v1/internal/storage/list", "GET", {"extension_id", "tenant_id", "prefix"}),
        ("/v1/internal/storage/download", "GET", {"extension_id", "tenant_id", "path"}),
        ("/v1/files", "GET", {"conversation_id", "limit", "owner_id", "project_id"}),
        ("/v1/users", "GET", {"limit", "offset", "role", "scope", "search"}),
        ("/v1/shares", "GET", {"direction", "include_revoked", "resource_type", "resource_id"}),
        ("/v1/extensions/{ext_id}/view-spec", "GET", {"slot"}),
        ("/v1/internal/billing/wallet/hold/expire", "POST", {"limit"}),
    ]
    for path, method, expected_params in expected_queries:
        assert path in routes, f"Missing route {path} in gateway OpenAPI snapshot"
        assert method in routes[path], f"Missing method {method} on {path}"
        actual = set(routes[path][method].get("query") or [])
        missing = expected_params - actual
        assert not missing, (
            f"{method} {path} missing expected query params in gateway OpenAPI: "
            f"{sorted(missing)} (gateway has {sorted(actual)})"
        )


def test_gateway_required_headers_idempotency_key_and_retry_policy():
    """Verify Idempotency-Key / If-Match / X-Service-Token / X-Acting-User / X-Imperal-Lane headers
    and strict retry policy (PUT only retried with Idempotency-Key; POST/PATCH/DELETE never retried)."""
    from imperal_sdk._gateway import GatewayClient, TransportLane, is_idempotent_method

    gw = GatewayClient(
        gateway_url="http://gw.internal",
        service_token="svc-secret",
        user_id="imp_u_alice",
        extension_id="ext-demo",
        tenant_id="t-1",
    )
    hdrs = gw._headers(
        lane=TransportLane.INTERACTIVE,
        idempotency_key="idem-123",
        if_match='"etag-v1"',
    )
    assert hdrs["X-Service-Token"] == "svc-secret"
    assert hdrs["X-Acting-User"] == "imp_u_alice"
    assert hdrs["X-Extension-ID"] == "ext-demo"
    assert hdrs["X-Tenant-ID"] == "t-1"
    assert hdrs["X-Imperal-Lane"] == "interactive"
    assert hdrs["Idempotency-Key"] == "idem-123"
    assert hdrs["If-Match"] == '"etag-v1"'

    # Idempotency retry rules (§5.2)
    assert is_idempotent_method("GET") is True
    assert is_idempotent_method("HEAD") is True
    assert is_idempotent_method("OPTIONS") is True
    assert is_idempotent_method("PUT") is False
    assert is_idempotent_method("PUT", headers={"Idempotency-Key": "k-1"}) is True
    assert is_idempotent_method("POST", headers={"Idempotency-Key": "k-1"}) is False
    assert is_idempotent_method("PATCH", headers={"Idempotency-Key": "k-1"}) is False
    assert is_idempotent_method("DELETE", headers={"Idempotency-Key": "k-1"}) is False


def test_gateway_error_code_contract_400_401_403_404_409_429():
    """Verify canonical SDK exception mapping for gateway HTTP error codes 400/401/403/404/409/429."""
    import httpx
    import pytest

    from imperal_sdk._gateway import raise_for_gateway_status
    from imperal_sdk.errors import APIError, AuthError, NotFoundError, RateLimitError

    def _resp(code: int, detail: str, headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.Response(
            status_code=code,
            json={"detail": detail},
            headers=headers or {},
        )

    # 400 Bad Request -> APIError(status_code=400)
    with pytest.raises(APIError) as exc_400:
        raise_for_gateway_status(_resp(400, "X-Acting-User is required"), op="POST /api/v1/signals/emit")
    assert exc_400.value.status_code == 400
    assert "X-Acting-User" in exc_400.value.message

    # 401 Unauthorized -> AuthError
    with pytest.raises(AuthError, match="Invalid token"):
        raise_for_gateway_status(_resp(401, "Invalid token"), op="GET /v1/actions")

    # 403 Forbidden -> AuthError
    with pytest.raises(AuthError, match="Scope denied"):
        raise_for_gateway_status(_resp(403, "Scope denied"), op="DELETE /v1/shares/1")

    # 404 Not Found -> NotFoundError(APIError, status_code=404)
    with pytest.raises(NotFoundError) as exc_404:
        raise_for_gateway_status(
            _resp(404, "Not found"), op="GET /v1/internal/store/ext/col/doc1", resource="doc1"
        )
    assert exc_404.value.status_code == 404

    # 409 Conflict (ETag / optimistic lock / duplicate) -> APIError(status_code=409)
    with pytest.raises(APIError) as exc_409:
        raise_for_gateway_status(_resp(409, "ETag mismatch"), op="PUT /v1/internal/store/ext/col/doc1")
    assert exc_409.value.status_code == 409
    assert "ETag mismatch" in exc_409.value.message

    # 429 Too Many Requests -> RateLimitError(APIError, status_code=429, retry_after=...)
    with pytest.raises(RateLimitError) as exc_429:
        raise_for_gateway_status(
            _resp(429, "Rate limit exceeded", headers={"Retry-After": "17"}),
            op="POST /v1/billing/topup",
        )
    assert isinstance(exc_429.value, APIError)
    assert exc_429.value.status_code == 429
    assert exc_429.value.retry_after == 17


