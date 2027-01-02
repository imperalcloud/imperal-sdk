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
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, AsyncIterator, Mapping
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from imperal_sdk._http_retry import retry_transient
from imperal_sdk._shared_http import shared_http
from imperal_sdk.errors import APIError, AuthError, NotFoundError, RateLimitError

log = logging.getLogger("imperal_sdk.gateway")

# Long enough for the slowest legitimate gateway read (a full user listing),
# short enough that a wedged call surfaces inside one chat turn rather than
# hanging the whole workflow.
DEFAULT_TIMEOUT = 15.0


class TransportLane(IntEnum):
    """Canonical 4-lane traffic isolation priority classes (Master Spec v1.1 §3.2).

    - ``CONTROL (0)``     - auth/refresh, PoP, consent, stop/cancel, heartbeat, steering
    - ``INTERACTIVE (1)`` - chat messages, live streaming, live room state, voice WS
    - ``DATA (2)``        - history pagination, ViewSpec data, file bus, media generation
    - ``BACKGROUND (3)``  - telemetry, analytics, code index resync, thumbnail prefetch
    """

    CONTROL = 0
    INTERACTIVE = 1
    DATA = 2
    BACKGROUND = 3

    @property
    def wire_name(self) -> str:
        """Canonical lowercase header value for ``X-Imperal-Lane``."""
        return _LANE_TO_NAME[self]

    @property
    def label(self) -> str:
        """Alias for :attr:`wire_name` (lowercase lane header name)."""
        return self.wire_name


_LANE_TO_NAME: dict[TransportLane, str] = {
    TransportLane.CONTROL: "control",
    TransportLane.INTERACTIVE: "interactive",
    TransportLane.DATA: "data",
    TransportLane.BACKGROUND: "background",
}

_NAME_TO_LANE: dict[str, TransportLane] = {
    "control": TransportLane.CONTROL,
    "0": TransportLane.CONTROL,
    "interactive": TransportLane.INTERACTIVE,
    "1": TransportLane.INTERACTIVE,
    "data": TransportLane.DATA,
    "2": TransportLane.DATA,
    "background": TransportLane.BACKGROUND,
    "3": TransportLane.BACKGROUND,
}


@dataclass(frozen=True)
class TransportLaneSpec:
    """Default latency & concurrency budget for a transport lane."""

    lane: TransportLane
    wire_name: str
    default_timeout: float
    max_concurrency: int


LANE_SPECS: dict[TransportLane, TransportLaneSpec] = {
    TransportLane.CONTROL: TransportLaneSpec(TransportLane.CONTROL, "control", 5.0, 32),
    TransportLane.INTERACTIVE: TransportLaneSpec(TransportLane.INTERACTIVE, "interactive", 15.0, 24),
    TransportLane.DATA: TransportLaneSpec(TransportLane.DATA, "data", 30.0, 16),
    TransportLane.BACKGROUND: TransportLaneSpec(TransportLane.BACKGROUND, "background", 60.0, 8),
}
TRANSPORT_LANE_SPECS = LANE_SPECS


def normalize_transport_lane(
    lane: TransportLane | int | str | None,
    *,
    default: TransportLane | None = None,
) -> TransportLane | None:
    """Normalize a lane value (enum, int 0..3, or lowercase name) to :class:`TransportLane`."""
    if lane is None:
        return default
    if isinstance(lane, TransportLane):
        return lane
    if isinstance(lane, bool):
        raise ValueError(f"Invalid transport lane: {lane!r}")
    if isinstance(lane, int):
        try:
            return TransportLane(lane)
        except ValueError as exc:
            raise ValueError(f"Invalid transport lane int {lane!r}; expected 0..3") from exc
    if isinstance(lane, str):
        key = lane.strip().lower()
        resolved = _NAME_TO_LANE.get(key)
        if resolved is not None:
            return resolved
        raise ValueError(
            f"Invalid transport lane {lane!r}; expected one of control, interactive, data, background (or 0..3)"
        )
    raise ValueError(f"Invalid transport lane type: {type(lane).__name__}")


def _has_header(headers: Mapping[str, str] | None, name: str) -> bool:
    if not headers:
        return False
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target and str(v or "").strip():
            return True
    return False


# HTTP methods safe to retry automatically on transient transport failure.
# GET/HEAD/OPTIONS are unconditionally safe; PUT is retried ONLY when paired
# with an explicit ``Idempotency-Key`` header. POST/PATCH/DELETE are NEVER
# blindly retried (Master Spec v1.1 §5.2).
SAFE_RETRY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT"})
_IDEMPOTENT_METHODS = IDEMPOTENT_METHODS


def is_idempotent_method(
    method: str,
    idempotent: bool | None = None,
    *,
    headers: Mapping[str, str] | None = None,
) -> bool:
    """Single source of truth for whether an HTTP call may be retried."""
    if idempotent is not None:
        return bool(idempotent)
    m = method.upper()
    if m in SAFE_RETRY_METHODS:
        return True
    if m == "PUT":
        return _has_header(headers, "Idempotency-Key")
    return False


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
    if resp.status_code == 429:
        headers = getattr(resp, "headers", None) or {}
        raw_retry = headers.get("retry-after") or headers.get("Retry-After")
        retry_after = 60
        if raw_retry is not None:
            try:
                retry_after = max(0, int(float(str(raw_retry).strip())))
            except (TypeError, ValueError):
                retry_after = 60
        raise RateLimitError(retry_after=retry_after)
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

    def to_stream_frame_v1(self) -> "StreamFrameV1":
        """Convert this raw SSE frame into a canonical :class:`StreamFrameV1`."""
        return StreamFrameV1.from_sse_frame(self)


@dataclass(frozen=True)
class StreamFrameV1:
    """Canonical multiplexed realtime event envelope (Master Spec v1.1 §3.2).

    Wire format locked with Auth Gateway:
    - ``lane`` is integer ``0 | 1 | 2 | 3`` (0=control, 1=interactive, 2=data,
      3=background). :meth:`from_dict` also accepts lowercase lane names.
    """

    v: int = 1
    event_id: str = ""
    lane: int = int(TransportLane.INTERACTIVE)
    scope: str = ""
    type: str = ""
    seq: int | None = None
    client_msg_id: str | None = None
    entity_id: str | None = None
    ts: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def transport_lane(self) -> TransportLane:
        return normalize_transport_lane(self.lane, default=TransportLane.INTERACTIVE)  # type: ignore[return-value]

    @property
    def is_revocation(self) -> bool:
        return self.type in ZERO_TRUST_REVOCATION_EVENTS

    @property
    def is_reset_required(self) -> bool:
        return self.type == "sync.reset_required"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "v": self.v,
            "event_id": self.event_id,
            "lane": int(self.transport_lane),
            "scope": self.scope,
            "type": self.type,
            "ts": self.ts,
            "payload": dict(self.payload),
        }
        if self.seq is not None:
            out["seq"] = self.seq
        if self.client_msg_id is not None:
            out["client_msg_id"] = self.client_msg_id
        if self.entity_id is not None:
            out["entity_id"] = self.entity_id
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "StreamFrameV1":
        if not isinstance(data, Mapping):
            return cls()
        raw_lane = data.get("lane", int(TransportLane.INTERACTIVE))
        try:
            norm_lane = int(normalize_transport_lane(raw_lane, default=TransportLane.INTERACTIVE))  # type: ignore[arg-type]
        except ValueError:
            norm_lane = int(TransportLane.INTERACTIVE)
        raw_seq = data.get("seq")
        seq_val: int | None = None
        if raw_seq is not None and not isinstance(raw_seq, bool):
            try:
                seq_val = int(raw_seq)
            except (TypeError, ValueError):
                seq_val = None
        raw_payload = data.get("payload")
        payload_val = dict(raw_payload) if isinstance(raw_payload, Mapping) else {}
        return cls(
            v=int(data.get("v", 1) or 1),
            event_id=str(data.get("event_id") or data.get("id") or ""),
            lane=norm_lane,
            scope=str(data.get("scope") or ""),
            type=str(data.get("type") or data.get("event") or ""),
            seq=seq_val,
            client_msg_id=(str(data["client_msg_id"]) if data.get("client_msg_id") is not None else None),
            entity_id=(str(data["entity_id"]) if data.get("entity_id") is not None else None),
            ts=str(data.get("ts") or ""),
            payload=payload_val,
        )

    @classmethod
    def from_sse_frame(cls, frame: SSEFrame) -> "StreamFrameV1":
        if isinstance(frame.data, Mapping):
            merged = dict(frame.data)
            if not merged.get("event_id") and frame.id:
                merged["event_id"] = frame.id
            if not merged.get("type") and frame.event:
                merged["type"] = frame.event
            if "payload" not in merged:
                envelope_keys = {"v", "event_id", "id", "lane", "scope", "type", "event", "seq", "client_msg_id", "entity_id", "ts"}
                rest = {k: v for k, v in merged.items() if k not in envelope_keys}
                merged["payload"] = rest
            return cls.from_dict(merged)
        return cls(
            v=1,
            event_id=frame.id,
            lane=int(TransportLane.INTERACTIVE),
            type=frame.event,
            payload={"data": frame.data} if frame.data not in ("", None) else {},
        )


@dataclass(frozen=True)
class MutationReceipt:
    """Canonical server receipt for Local-First Mutation Contract (Master Spec §3.2)."""

    canonical_id: str = ""
    server_seq: int | None = None
    etag: str = ""
    client_mutation_id: str = ""
    data: Any = None
    status_code: int = 200

    @classmethod
    def from_response(
        cls,
        resp: Any,
        payload: Any,
        *,
        client_mutation_id: str = "",
    ) -> "MutationReceipt":
        headers = getattr(resp, "headers", None) or {}
        etag = str(headers.get("etag") or headers.get("ETag") or "")
        canonical_id = ""
        server_seq: int | None = None
        if isinstance(payload, Mapping):
            canonical_id = str(
                payload.get("canonical_id")
                or payload.get("id")
                or payload.get("message_id")
                or ""
            )
            if not etag and payload.get("etag"):
                etag = str(payload.get("etag"))
            raw_seq = payload.get("server_seq") if "server_seq" in payload else payload.get("seq")
            if raw_seq is not None and not isinstance(raw_seq, bool):
                try:
                    server_seq = int(raw_seq)
                except (TypeError, ValueError):
                    server_seq = None
            if not client_mutation_id and payload.get("client_mutation_id"):
                client_mutation_id = str(payload.get("client_mutation_id"))
        return cls(
            canonical_id=canonical_id,
            server_seq=server_seq,
            etag=etag,
            client_mutation_id=client_mutation_id,
            data=payload,
            status_code=int(getattr(resp, "status_code", 200) or 200),
        )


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
        "_default_lane",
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
        default_lane: TransportLane | str | int | None = None,
    ) -> None:
        self._gateway_url = (gateway_url or "").rstrip("/")
        self._service_token = service_token or ""
        self._user_id = user_id or ""
        self._extension_id = extension_id or ""
        self._tenant_id = tenant_id or ""
        self._auth_token = auth_token or ""
        self._call_token = call_token or ""
        self._default_lane = normalize_transport_lane(default_lane)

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

    def _headers(
        self,
        *,
        acting_user: str = "",
        lane: TransportLane | str | int | None = None,
        idempotency_key: str = "",
        if_match: str = "",
    ) -> dict[str, str]:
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
        eff_lane = normalize_transport_lane(
            lane if lane is not None else self._default_lane
        )
        if eff_lane is not None:
            h["X-Imperal-Lane"] = eff_lane.label
        idem = (idempotency_key or "").strip()
        if idem:
            h["Idempotency-Key"] = idem
        etag = (if_match or "").strip()
        if etag:
            h["If-Match"] = etag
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
        lane: TransportLane | str | int | None = None,
        idempotency_key: str = "",
        if_match: str = "",
        http_client: Any | None = None,
        http_factory: Any | None = None,
    ) -> Any:
        """Execute one authenticated HTTP request and return the raw httpx.Response.

        Single source of truth for URL resolution, canonical headers,
        4-lane transport isolation (``X-Imperal-Lane``), Local-First mutation
        headers (``Idempotency-Key`` / ``If-Match``), idempotency-guarded
        transient retries, and shared pool access across all SDK gateway clients.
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
        eff_lane = normalize_transport_lane(
            lane if lane is not None else self._default_lane
        )
        headers = self._headers(
            acting_user=acting_user,
            lane=eff_lane,
            idempotency_key=idempotency_key,
            if_match=if_match,
        )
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

        should_retry = is_idempotent_method(
            method_upper, idempotent, headers=headers
        )
        pool_factory = http_factory or shared_http
        lane_label = eff_lane.label if eff_lane is not None else None

        async def _once():
            if http_client is not None:
                return await _dispatch(http_client)
            if pool_factory is shared_http and lane_label is not None:
                async with shared_http(timeout=timeout, lane=lane_label) as client:
                    return await _dispatch(client)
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
                    idempotent: bool | None = None,
                    lane: TransportLane | str | int | None = None,
                    idempotency_key: str = "",
                    if_match: str = "") -> Any:
        """One authenticated gateway call. Returns parsed JSON.

        Raises :class:`NotFoundError` on 404, :class:`AuthError` on 401/403,
        :class:`APIError` on any other non-2xx. Transient transport failures
        are retried by the shared policy ONLY for idempotent methods
        (``GET``/``HEAD``/``OPTIONS``, or ``PUT`` with ``Idempotency-Key``)
        unless ``idempotent=True`` is passed explicitly.
        """
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway")

        method_upper = method.upper()
        url = f"{self._gateway_url}{path}"
        op = f"{method_upper} {path}"
        eff_lane = normalize_transport_lane(
            lane if lane is not None else self._default_lane
        )
        headers = self._headers(
            lane=eff_lane,
            idempotency_key=idempotency_key,
            if_match=if_match,
        )
        if extra_headers:
            headers.update(extra_headers)

        if transport is not None:
            t_kwargs: dict[str, Any] = {
                "headers": headers,
                "params": params,
                "json_data": json,
                "timeout": timeout,
                "op": op,
                "idempotent": idempotent,
            }
            if eff_lane is not None:
                t_kwargs["lane"] = eff_lane.label
            return await transport.request(method_upper, url, **t_kwargs)

        resp = await self._request_raw(
            method_upper,
            path,
            params=params,
            json=json,
            timeout=timeout,
            extra_headers=extra_headers,
            idempotent=idempotent,
            lane=eff_lane,
            idempotency_key=idempotency_key,
            if_match=if_match,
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

    async def _mutate(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict | None = None,
        client_mutation_id: str = "",
        idempotency_key: str = "",
        if_match: str = "",
        lane: TransportLane | str | int | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        resource: str = "",
        extra_headers: dict[str, str] | None = None,
        idempotent: bool | None = None,
    ) -> MutationReceipt:
        """Execute a Local-First mutation and return a canonical :class:`MutationReceipt`.

        Wires ``client_mutation_id`` into the JSON body (when a dict is passed
        and does not already include it), sends ``Idempotency-Key`` (from
        ``idempotency_key`` or ``client_mutation_id``) and optional ``If-Match``,
        and extracts ``canonical_id``, ``server_seq``, and ``etag`` from the
        gateway response.
        """
        eff_mut_id = (client_mutation_id or "").strip()
        eff_idem = (idempotency_key or eff_mut_id).strip()
        body: dict[str, Any] | None = dict(json) if isinstance(json, dict) else json
        if isinstance(body, dict) and eff_mut_id and "client_mutation_id" not in body:
            body["client_mutation_id"] = eff_mut_id

        method_upper = method.upper()
        op = f"{method_upper} {path}"
        resp = await self._request_raw(
            method_upper,
            path,
            params=params,
            json=body,
            timeout=timeout,
            extra_headers=extra_headers,
            idempotent=idempotent,
            lane=lane,
            idempotency_key=eff_idem,
            if_match=if_match,
        )
        raise_for_gateway_status(
            resp, op=op, resource=resource or path, detail_ctx=str(params or body or "")
        )
        if not resp.content:
            payload: Any = {}
        else:
            try:
                payload = resp.json()
            except Exception:
                payload = {"raw": resp.text}
        return MutationReceipt.from_response(
            resp, payload, client_mutation_id=eff_mut_id
        )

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
        lane: TransportLane | str | int | None = None,
    ) -> ConditionalResult:
        """ETag-aware ultra-lightweight read supporting ``If-None-Match`` / HTTP 304."""
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway")

        url = f"{self._gateway_url}{path}"
        op = f"{method} {path}"
        eff_lane = normalize_transport_lane(
            lane if lane is not None else self._default_lane
        )
        headers = self._headers(lane=eff_lane)
        if extra_headers:
            headers.update(extra_headers)
        tag = (if_none_match or "").strip()
        if tag:
            headers["If-None-Match"] = tag
        lane_label = eff_lane.label if eff_lane is not None else None

        async def _once():
            async with shared_http(timeout=timeout, lane=lane_label) as client:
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
        lane: TransportLane | str | int | None = None,
    ) -> AsyncIterator[SSEFrame]:
        """Zero-Trust SSE stream consumer over header-authenticated HTTP.

        Never places credentials in query parameters, forwards HMAC-bound
        ``Last-Event-ID`` cursors via HTTP header, sends ``X-Imperal-Lane``
        when configured, and immediately stops yielding after a gateway
        revocation frame (``access_revoked`` / ``session_revoked`` /
        ``stream_revoked``) when ``stop_on_revocation=True``.
        """
        if not self._gateway_url:
            raise APIError(
                "No gateway URL available in this context — the SDK client "
                "was built without one (typically a mock context).", 0,
                "no_gateway")

        url = f"{self._gateway_url}{path}"
        op = f"GET {path}"
        eff_lane = normalize_transport_lane(
            lane if lane is not None else self._default_lane
        )
        headers = self._headers(lane=eff_lane)
        headers["Accept"] = "text/event-stream"
        headers["Cache-Control"] = "no-cache"
        if extra_headers:
            headers.update(extra_headers)
        cursor = (last_event_id or "").strip()
        if cursor:
            headers["Last-Event-ID"] = cursor
        lane_label = eff_lane.label if eff_lane is not None else None

        async with shared_http(timeout=timeout, lane=lane_label) as client:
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
