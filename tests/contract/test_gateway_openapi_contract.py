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
            elif attr in {"_call", "_call_conditional", "request", "pop_headers"} and len(node.args) >= 2:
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
