# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""``ctx.realtime`` — Telegram-like Realtime Sync & Zero-Trust Stream client.

Provides strict, header-authenticated access to:
- ``GET /v1/events/contract`` — canonical Realtime Chat Sync v1 contract metadata
- ``GET /v1/events/stream`` — Channel A account/collab/agents SSE with scope filtering
- ``GET /v1/agent/sessions/{session_id}/stream`` — shared/own agent terminal SSE

Zero-Trust invariants enforced client-side:
1. Credentials are NEVER placed into query strings (header-only auth).
2. ``Last-Event-ID`` cursors are transmitted via HTTP header for HMAC-bound
   replay protection.
3. Any revocation frame (``access_revoked``, ``session_revoked``,
   ``stream_revoked``) immediately terminates iteration by default.
"""
from __future__ import annotations

from typing import Any, AsyncIterator, Iterable

from imperal_sdk._gateway import (
    GatewayClient,
    SSEFrame,
    StreamFrameV1,
    TransportLane,
    require,
)

REALTIME_SCOPES: frozenset[str] = frozenset({
    "conversation",
    "agents",
    "collab",
    "tasks",
    "notifications",
    "files",
    "billing",
    "system",
    "tray",
    "room",
    "consent",
    "sync",
})

_SCOPE_ALIASES: dict[str, str] = {
    "chat": "conversation",
    "conversations": "conversation",
    "agent": "agents",
    "share": "collab",
    "shares": "collab",
    "presence": "collab",
    "task": "tasks",
    "notification": "notifications",
    "file": "files",
}


def normalize_event_scopes(scopes: Iterable[str] | str | None) -> tuple[str, ...]:
    """Validate and deduplicate Channel A SSE event scopes deterministically.

    Accepts either a comma-separated string or any iterable of scope names.
    Raises ``ValueError`` on unknown scopes so clients fail fast instead of
    silently drifting from the Auth Gateway contract.
    """
    if scopes is None:
        return ()
    if isinstance(scopes, str):
        raw_items = [part.strip() for part in scopes.split(",")]
    else:
        raw_items = []
        for item in scopes:
            if not isinstance(item, str):
                raise ValueError(f"scope must be str, got {type(item).__name__}")
            for part in item.split(","):
                raw_items.append(part.strip())

    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not raw:
            continue
        key = raw.lower()
        canonical = _SCOPE_ALIASES.get(key, key)
        if canonical not in REALTIME_SCOPES:
            raise ValueError(
                f"unknown realtime scope {raw!r}; allowed: {sorted(REALTIME_SCOPES)}"
            )
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return tuple(out)


class RealtimeClient(GatewayClient):
    """Consume Auth Gateway Channel A and Agent Session Zero-Trust SSE streams."""

    async def contract(self) -> dict[str, Any]:
        """Fetch canonical Realtime Chat Sync v1 contract from ``GET /v1/events/contract``."""
        return await self._call(
            "GET",
            "/v1/events/contract",
            resource="events_contract",
        )

    async def stream_account_events(
        self,
        *,
        scopes: Iterable[str] | str | None = None,
        source_types: Iterable[str] | str | None = None,
        tenant_id: str | None = None,
        last_event_id: str | None = None,
        timeout: float = 300.0,
        stop_on_revocation: bool = True,
        lane: TransportLane | str | int | None = TransportLane.INTERACTIVE,
    ) -> AsyncIterator[SSEFrame]:
        """Channel A SSE stream (``GET /v1/events/stream``) with strict scope filtering.

        Pass ``scopes=("conversation", "agents", "collab")`` to receive only
        the minimal slice needed by a surface — zero wasted bandwidth.
        """
        params: dict[str, Any] = {}
        norm_scopes = normalize_event_scopes(scopes)
        if norm_scopes:
            params["scopes"] = ",".join(norm_scopes)

        if source_types is not None:
            if isinstance(source_types, str):
                st = ",".join(p.strip() for p in source_types.split(",") if p.strip())
            else:
                st = ",".join(str(p).strip() for p in source_types if str(p).strip())
            if st:
                params["source_types"] = st

        if tenant_id:
            params["tenant_id"] = tenant_id

        async for frame in self._stream_sse(
            "/v1/events/stream",
            params=params or None,
            last_event_id=last_event_id,
            timeout=timeout,
            resource="events_stream",
            stop_on_revocation=stop_on_revocation,
            lane=lane,
        ):
            yield frame

    async def stream_frames_v1(
        self,
        *,
        scopes: Iterable[str] | str | None = None,
        source_types: Iterable[str] | str | None = None,
        tenant_id: str | None = None,
        last_event_id: str | None = None,
        timeout: float = 300.0,
        stop_on_revocation: bool = True,
        lane: TransportLane | str | int | None = TransportLane.INTERACTIVE,
    ) -> AsyncIterator[StreamFrameV1]:
        """Consume ``GET /v1/events/stream`` as canonical :class:`StreamFrameV1` envelopes."""
        async for raw in self.stream_account_events(
            scopes=scopes,
            source_types=source_types,
            tenant_id=tenant_id,
            last_event_id=last_event_id,
            timeout=timeout,
            stop_on_revocation=stop_on_revocation,
            lane=lane,
        ):
            yield raw.to_stream_frame_v1()

    async def stream_agent_session(
        self,
        session_id: str,
        *,
        observe: bool = True,
        mode: str | None = None,
        owner_id: str | None = None,
        project_id: str | None = None,
        last_event_id: str | None = None,
        timeout: float = 300.0,
        stop_on_revocation: bool = True,
        lane: TransportLane | str | int | None = TransportLane.INTERACTIVE,
    ) -> AsyncIterator[SSEFrame]:
        """Observe an own or shared agent session stream (``GET /v1/agent/sessions/{session_id}/stream``).

        Passes ``owner_id`` / ``project_id`` for Zero-Trust Tenant Vault
        project-inherited authorization and terminates immediately on live
        share or session revocation.
        """
        sid = require(session_id, "session_id")
        params: dict[str, Any] = {"observe": observe}
        if mode:
            params["mode"] = mode
        if owner_id:
            params["owner_id"] = owner_id
        if project_id:
            params["project_id"] = project_id

        async for frame in self._stream_sse(
            f"/v1/agent/sessions/{sid}/stream",
            params=params,
            last_event_id=last_event_id,
            timeout=timeout,
            resource="agent_session_stream",
            stop_on_revocation=stop_on_revocation,
            lane=lane,
        ):
            yield frame
