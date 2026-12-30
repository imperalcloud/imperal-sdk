# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""One way to call the Auth Gateway from an SDK client.

WHY THIS EXISTS. Before 5.12.0 every namespace that needed a gateway route
re-implemented the same four steps: build the header set, open a client from
the shared pool, decide which failures are worth retrying, and turn a non-2xx
body into something a caller can act on. Store, notify, secrets and billing
each carry their own copy — and extensions that needed a route no namespace
covered wrote a fifth copy by hand, inside the extension.

That hand-rolled fifth copy is the actual problem: ten extensions in this
tree were assembling ``httpx`` calls against ``/v1/...`` because the SDK had
no client for the route. Every one of them re-invented header names, error
messages and retry behaviour, and every one of them drifts on the day the
gateway changes. The fix is not another copy — it is a base thin enough that
adding a namespace costs a few lines, so there is never a reason to reach
past the SDK again.

WHAT IT DELIBERATELY DOES NOT DO. No caching, no response models, no
per-route knowledge. Those belong to the namespace on top. This layer knows
exactly one thing: how to make one authenticated call and report the outcome
honestly.
"""
from __future__ import annotations

import copy
import json as _json
import logging
from dataclasses import dataclass
from typing import Any, AsyncIterator

from imperal_sdk._http_retry import retry_transient
from imperal_sdk._shared_http import shared_http
from imperal_sdk.errors import APIError, AuthError, NotFoundError

log = logging.getLogger("imperal_sdk.gateway")

# Long enough for the slowest legitimate gateway read (a full user listing),
# short enough that a wedged call surfaces inside one chat turn rather than
# hanging the whole workflow.
DEFAULT_TIMEOUT = 15.0

# HTTP methods safe to retry automatically on transient transport failure.
# Non-idempotent methods (POST, PATCH, DELETE) must NOT be retried by default
# to prevent duplicate mutations, charges, or masked delete outcomes.
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT"})
_IDEMPOTENT_METHODS = IDEMPOTENT_METHODS


def is_idempotent_method(method: str, idempotent: bool | None = None) -> bool:
    """Single source of truth for whether an HTTP call may be retried."""
    if idempotent is not None:
        return bool(idempotent)
    return method.upper() in IDEMPOTENT_METHODS


def raise_for_gateway_status(
    resp: Any,
    *,
    op: str,
    resource: str = "",
    detail_ctx: str = "",
) -> None:
    """Translate non-2xx Auth Gateway responses into canonical SDK exceptions."""
    if resp.status_code == 404:
        raise NotFoundError(resource or op, detail_ctx)
    if resp.status_code in (401, 403):
        raise AuthError(_detail(resp) or f"Not permitted: {op}")
    if resp.status_code >= 400:
        raise APIError(_detail(resp) or f"{op} failed", resp.status_code)

# Zero-Trust SSE termination event names emitted by Auth Gateway stream_guard.
ZERO_TRUST_REVOCATION_EVENTS = frozenset({
    "access_revoked",
    "session_revoked",
    "stream_revoked",
})


@dataclass(frozen=True)
class ConditionalResult:
    """Result of an ETag-aware (``If-None-Match``) gateway read.

    When the server answers ``304 Not Modified``, ``not_modified`` is ``True``
    and ``data`` is ``None`` so callers keep their cached copy with zero JSON
    parsing and minimal wire bytes.
    """

    data: Any
    etag: str = ""
    not_modified: bool = False
    status_code: int = 200


@dataclass(frozen=True)
class SSEFrame:
    """One parsed Server-Sent Events frame from an authenticated gateway stream."""

    event: str
    data: Any
    id: str = ""
    retry_ms: int | None = None
    raw_data: str = ""

    @property
    def is_revocation(self) -> bool:
        """True when the gateway signaled immediate Zero-Trust stream termination."""
        return self.event in ZERO_TRUST_REVOCATION_EVENTS


def _parse_sse_block(lines: list[str]) -> SSEFrame | None:
    """Parse one blank-line-terminated SSE event block into an :class:`SSEFrame`."""
    event_name = "message"
    event_id = ""
    retry_ms: int | None = None
    data_lines: list[str] = []

    for raw in lines:
        if not raw or raw.startswith(":"):
            continue
        field, sep, value = raw.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            event_name = value.strip() or "message"
        elif field == "id":
            if "\x00" not in value:
                event_id = value.strip()
        elif field == "retry":
            try:
                retry_ms = int(value.strip())
            except ValueError:
                pass
        elif field == "data":
            data_lines.append(value)

    if not data_lines and event_name == "message" and not event_id and retry_ms is None:
        return None

    raw_data = "\n".join(data_lines)
    parsed: Any = raw_data
    if raw_data:
        try:
            parsed = _json.loads(raw_data)
        except Exception:
            parsed = raw_data

    # Support unnamed gateway frames carrying {"type": "..."} as canonical event name.
    if event_name == "message" and isinstance(parsed, dict):
        inner_type = parsed.get("type")
        if isinstance(inner_type, str) and inner_type.strip():
            event_name = inner_type.strip()

    return SSEFrame(
        event=event_name,
        data=parsed,
        id=event_id,
        retry_ms=retry_ms,
        raw_data=raw_data,
    )


class GatewayClient:
    """Base for SDK namespaces that call Auth Gateway routes.

    Subclasses declare methods; they never touch httpx, headers or retries.

    The acting user matters as much as the token. A service token alone says
    *which app* is calling; ``X-Acting-User`` says *on whose behalf*. Routes
    that own per-user data refuse the first without the second rather than
    defaulting to somebody — which is exactly the behaviour to inherit, not
    to work around.
    """

    __slots__ = (
        "_gateway_url",
        "_service_token",
        "_user_id",
        "_extension_id",
        "_tenant_id",
        "_auth_token",
        "_call_token",
    )

    def __init__(
        self,
        gateway_url: str,
        service_token: str = "",
        user_id: str = "",
        extension_id: str = "",
        tenant_id: str = "",
        *,
        auth_token: str = "",
        call_token: str = "",
    ) -> None:
        self._gateway_url = (gateway_url or "").rstrip("/")
        self._service_token = service_token or ""
        self._user_id = user_id or ""
        self._extension_id = extension_id or ""
        self._tenant_id = tenant_id or ""
        self._auth_token = auth_token or ""
        self._call_token = call_token or ""

    # -- re-scoping -----------------------------------------------------

    def for_user(self, user_id: str):
        """A copy of this client acting for a different user.

        Mirrors ``StoreClient.for_user`` / ``NotifyClient.for_user`` so every
        per-user namespace re-scopes the same way. Returns the concrete
        subclass, not the base, so chained calls keep their real type and
        subclass attributes stay intact.
        """
        uid = (user_id or "").strip() if isinstance(user_id, str) else ""
        if not uid:
            raise ValueError("for_user() needs a non-empty user_id")
        clone = copy.copy(self)
        clone._user_id = uid
        return clone

    @property
    def user_id(self) -> str:
        """The user this client is acting for."""
        return self._user_id

    # -- the one call ---------------------------------------------------

    def _headers(self, *, acting_user: str = "") -> dict[str, str]:
        h: dict[str, str] = {}
        if self._service_token:
            h["X-Service-Token"] = self._service_token
        if self._call_token:
            h["Authorization"] = f"ImperalCallToken {self._call_token}"
        elif not self._service_token and self._auth_token:
            h["Authorization"] = f"Bearer {self._auth_token}"
        # Only send what we actually know. An empty X-Acting-User or the
        # pseudo-identity "__system__" is never forwarded as a real user.
        eff_user = (acting_user or self._user_id or "").strip()
        if eff_user and eff_user != "__system__":
            h["X-Acting-User"] = eff_user
        if self._extension_id:
            h["X-Extension-ID"] = self._extension_id
        if self._tenant_id:
            h["X-Tenant-ID"] = self._tenant_id
        return h

    async def _request_raw(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json: dict | list | None = None,
        content: bytes | str | None = None,
        data: dict | None = None,
        files: Any | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        extra_headers: dict[str, str] | None = None,
        acting_user: str = "",
        idempotent: bool | None = None,
        http_client: Any | None = None,
        http_factory: Any | None = None,
    ) -> Any:
        """Execute one authenticated HTTP request and return the raw httpx.Response.

        Single source of truth for URL resolution, canonical headers,
        idempotency-guarded transient retries, and shared pool access across
        all SDK gateway clients.
        """
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway",
            )

        method_upper = method.upper()
        url = f"{self._gateway_url}{path}"
        op = f"{method_upper} {path}"
        headers = self._headers(acting_user=acting_user)
        if extra_headers:
            headers.update(extra_headers)

        req_kwargs: dict[str, Any] = {"headers": headers}
        if params is not None:
            req_kwargs["params"] = params
        if json is not None:
            req_kwargs["json"] = json
        if content is not None:
            req_kwargs["content"] = content
        if data is not None:
            req_kwargs["data"] = data
        if files is not None:
            req_kwargs["files"] = files

        async def _dispatch(client: Any) -> Any:
            if hasattr(client, "request"):
                return await client.request(method_upper, url, **req_kwargs)
            # Support minimal test doubles that only expose .get/.post/etc.
            verb_fn = getattr(client, method_upper.lower())
            return await verb_fn(url, **req_kwargs)

        should_retry = is_idempotent_method(method_upper, idempotent)
        pool_factory = http_factory or shared_http

        async def _once():
            if http_client is not None:
                return await _dispatch(http_client)
            async with pool_factory(timeout=timeout) as client:
                return await _dispatch(client)

        return (
            await retry_transient(_once, op=op)
            if should_retry
            else await _once()
        )

    async def _call(self, method: str, path: str, *,
                    params: dict | None = None,
                    json: dict | list | None = None,
                    timeout: float = DEFAULT_TIMEOUT,
                    resource: str = "",
                    transport: Any | None = None,
                    extra_headers: dict[str, str] | None = None,
                    idempotent: bool | None = None) -> Any:
        """One authenticated gateway call. Returns parsed JSON.

        Raises :class:`NotFoundError` on 404, :class:`AuthError` on 401/403,
        :class:`APIError` on any other non-2xx. Transient transport failures
        are retried by the shared policy ONLY for idempotent methods
        (``GET``/``HEAD``/``OPTIONS``/``PUT``) unless ``idempotent=True`` is
        passed explicitly.
        """
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway")

        method_upper = method.upper()
        url = f"{self._gateway_url}{path}"
        op = f"{method_upper} {path}"
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)

        if transport is not None:
            return await transport.request(
                method_upper, url, headers=headers,
                params=params, json_data=json, timeout=timeout, op=op,
                idempotent=idempotent,
            )

        resp = await self._request_raw(
            method_upper,
            path,
            params=params,
            json=json,
            timeout=timeout,
            extra_headers=extra_headers,
            idempotent=idempotent,
        )
        raise_for_gateway_status(
            resp, op=op, resource=resource or path, detail_ctx=str(params or json or "")
        )

        if not resp.content:
            return {}
        try:
            return resp.json()
        except Exception:
            return {"raw": resp.text}

    async def _call_conditional(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        if_none_match: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        resource: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> ConditionalResult:
        """ETag-aware ultra-lightweight read supporting ``If-None-Match`` / HTTP 304."""
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway")

        url = f"{self._gateway_url}{path}"
        op = f"{method} {path}"
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)
        tag = (if_none_match or "").strip()
        if tag:
            headers["If-None-Match"] = tag

        async def _once():
            async with shared_http(timeout=timeout) as client:
                return await client.request(
                    method, url, params=params, headers=headers,
                )

        resp = await retry_transient(_once, op=op)
        resp_etag = resp.headers.get("etag") or resp.headers.get("ETag") or tag

        if resp.status_code == 304:
            return ConditionalResult(
                data=None,
                etag=resp_etag,
                not_modified=True,
                status_code=304,
            )
        if resp.status_code == 404:
            raise NotFoundError(resource or path, str(params or ""))
        if resp.status_code in (401, 403):
            raise AuthError(_detail(resp) or f"Not permitted: {op}")
        if resp.status_code >= 400:
            raise APIError(_detail(resp) or f"{op} failed", resp.status_code)

        if not resp.content:
            payload: Any = {}
        else:
            try:
                payload = resp.json()
            except Exception:
                payload = {"raw": resp.text}

        return ConditionalResult(
            data=payload,
            etag=resp_etag,
            not_modified=False,
            status_code=resp.status_code,
        )

    async def _stream_sse(
        self,
        path: str,
        *,
        params: dict | None = None,
        last_event_id: str | None = None,
        timeout: float = 300.0,
        resource: str = "",
        extra_headers: dict[str, str] | None = None,
        stop_on_revocation: bool = True,
    ) -> AsyncIterator[SSEFrame]:
        """Zero-Trust SSE stream consumer over header-authenticated HTTP.

        Never places credentials in query parameters, forwards HMAC-bound
        ``Last-Event-ID`` cursors via HTTP header, and immediately stops
        yielding after a gateway revocation frame (``access_revoked`` /
        ``session_revoked`` / ``stream_revoked``) when ``stop_on_revocation=True``.
        """
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway")

        url = f"{self._gateway_url}{path}"
        op = f"GET {path}"
        headers = self._headers()
        headers["Accept"] = "text/event-stream"
        headers["Cache-Control"] = "no-cache"
        if extra_headers:
            headers.update(extra_headers)
        cursor = (last_event_id or "").strip()
        if cursor:
            headers["Last-Event-ID"] = cursor

        async with shared_http(timeout=timeout) as client:
            async with client.stream("GET", url, params=params, headers=headers) as resp:
                if resp.status_code == 404:
                    await resp.aread()
                    raise NotFoundError(resource or path, str(params or ""))
                if resp.status_code in (401, 403):
                    await resp.aread()
                    raise AuthError(_detail(resp) or f"Not permitted: {op}")
                if resp.status_code >= 400:
                    await resp.aread()
                    raise APIError(_detail(resp) or f"{op} failed", resp.status_code)

                buf: list[str] = []
                async for line in resp.aiter_lines():
                    if line == "":
                        if buf:
                            frame = _parse_sse_block(buf)
                            buf = []
                            if frame is not None:
                                yield frame
                                if stop_on_revocation and frame.is_revocation:
                                    return
                    else:
                        buf.append(line)
                if buf:
                    frame = _parse_sse_block(buf)
                    if frame is not None:
                        yield frame


def require(value: str, name: str) -> str:
    """Return ``value`` stripped, or raise if it is blank.

    WHY THIS IS NOT ``if not value``. A whitespace-only id is falsy to a
    human and truthy to Python: ``"   "`` sailed through the obvious guard
    and became ``/v1/conversations/   /messages``, a request the gateway can
    only reject in a confusing way. Every namespace validates the same way
    through here, and gets the stripped value back so the caller cannot
    accidentally interpolate the padded original.
    """
    text = (value or "").strip() if isinstance(value, str) else ""
    if not text:
        raise ValueError(f"{name} is required")
    return text


def _detail(resp) -> str:
    """The gateway's own explanation, when it gave one."""
    try:
        body = resp.json()
    except Exception:
        return (resp.text or "")[:300]
    if isinstance(body, dict):
        d = body.get("detail") or body.get("message") or body.get("error")
        if d:
            return str(d)[:300]
    return str(body)[:300]
