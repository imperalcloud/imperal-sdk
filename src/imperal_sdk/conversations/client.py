# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""``ctx.conversations`` — the Thoughts Room, from inside an extension.

The room holds every conversation a user has with Webbee, across panel,
Telegram and terminal. It is a first-class platform surface, so reaching it
should not require an extension to know a single URL — before this namespace
existed, the one app that needed it hand-rolled six ``httpx`` calls, and any
second app would have hand-rolled them again, differently.

ISOLATION IS STRUCTURAL. Every route here is owner-scoped by construction:
the gateway resolves the acting user from ``X-Acting-User`` and accepts no
user_id parameter at all. There is no shape of request that could ask for
somebody else's history — the isolation is not a check that could be
forgotten, it is the absence of a way to express the question.

WHY THE ROUTES ARE NOT JUST CRUD. Two stores must stay in step: the LIVE
chat record every surface is reading right now, and the per-thread archive.
``list`` mirrors the live thread before reading so counts are true;
``activate`` archives the current thread before switching; ``delete`` clears
the live record and opens a replacement when the deleted thread was the live
one. That logic lives in the gateway, once. This client asks for it — it
does not reimplement it.
"""
from __future__ import annotations

from typing import Any, AsyncIterator

from imperal_sdk._gateway import (
    ConditionalResult,
    GatewayClient,
    SSEFrame,
    require,
)

_BASE = "/v1/conversations"


class ConversationsClient(GatewayClient):
    """Read and steer the acting user's own or shared conversation threads."""

    async def list(self, *, limit: int = 50,
                   include_archived: bool = False,
                   project_id: str | None = None,
                   owner_id: str | None = None) -> dict:
        """Threads for the acting user (or shared project owner) — pinned first, then newest.

        Returns the gateway payload: ``{"conversations": [...],
        "active_id": "..."}``. ``active_id`` is the thread every surface is
        reading at this moment; compare against it rather than guessing which
        row is live.

        The live thread is mirrored into the archive before the listing is
        built, so a conversation the user is typing in right now reports its
        real message count instead of the state it had when they last
        switched away.
        """
        params: dict[str, Any] = {
            "limit": limit,
            "include_archived": include_archived,
        }
        if project_id:
            params["project_id"] = project_id
        if owner_id:
            params["owner_id"] = owner_id
        return await self._call(
            "GET", _BASE,
            params=params,
            resource="conversations",
        )

    async def list_conditional(
        self,
        *,
        limit: int = 50,
        include_archived: bool = False,
        project_id: str | None = None,
        owner_id: str | None = None,
        if_none_match: str = "",
    ) -> ConditionalResult:
        """Ultra-lightweight ETag/304 listing of conversations."""
        params: dict[str, Any] = {
            "limit": limit,
            "include_archived": include_archived,
        }
        if project_id:
            params["project_id"] = project_id
        if owner_id:
            params["owner_id"] = owner_id
        return await self._call_conditional(
            "GET", _BASE,
            params=params,
            if_none_match=if_none_match,
            resource="conversations",
        )

    async def shared(self, *, limit: int = 50) -> dict:
        """Conversations shared with the acting user (``GET /v1/conversations/shared``)."""
        return await self._call(
            "GET", f"{_BASE}/shared",
            params={"limit": limit},
            resource="conversations",
        )

    async def messages(self, conversation_id: str, *, limit: int = 50,
                       before_seq: int | None = None,
                       after_seq: int | None = None,
                       owner_id: str | None = None) -> dict:
        """Messages inside one thread, oldest-first, with delta catch-up support.

        Pass ``after_seq`` for ultra-lightweight Telegram-like catch-up after
        reconnection, and ``owner_id`` when opening a shared conversation.
        """
        conversation_id = require(conversation_id, "conversation_id")
        params: dict[str, Any] = {"limit": limit}
        if before_seq is not None:
            params["before_seq"] = before_seq
        if after_seq is not None:
            params["after_seq"] = after_seq
        if owner_id:
            params["owner_id"] = owner_id
        return await self._call(
            "GET", f"{_BASE}/{conversation_id}/messages",
            params=params, resource="conversation",
        )

    async def messages_conditional(
        self,
        conversation_id: str,
        *,
        limit: int = 50,
        before_seq: int | None = None,
        after_seq: int | None = None,
        owner_id: str | None = None,
        if_none_match: str = "",
    ) -> ConditionalResult:
        """ETag/304-aware message read for lightweight polling/catch-up."""
        conversation_id = require(conversation_id, "conversation_id")
        params: dict[str, Any] = {"limit": limit}
        if before_seq is not None:
            params["before_seq"] = before_seq
        if after_seq is not None:
            params["after_seq"] = after_seq
        if owner_id:
            params["owner_id"] = owner_id
        return await self._call_conditional(
            "GET", f"{_BASE}/{conversation_id}/messages",
            params=params,
            if_none_match=if_none_match,
            resource="conversation",
        )

    async def steer(
        self,
        conversation_id: str,
        *,
        text: str,
        owner_id: str | None = None,
    ) -> dict:
        """Send a live steer instruction to an active thread (``SteerConversation``)."""
        conversation_id = require(conversation_id, "conversation_id")
        body: dict[str, Any] = {"text": require(text, "text")}
        params: dict[str, Any] | None = None
        if owner_id:
            body["owner_id"] = owner_id
            params = {"owner_id": owner_id}
        return await self._call(
            "POST", f"{_BASE}/{conversation_id}/steer",
            params=params,
            json=body,
            resource="conversation",
        )

    async def control(
        self,
        conversation_id: str,
        *,
        action: str,
        mode: str | None = None,
        text: str | None = None,
        turn_id: str | None = None,
        surface: str | None = None,
        owner_id: str | None = None,
    ) -> dict:
        """Send a control command (stop/pause/resume/mode) matching ``ControlConversation``."""
        conversation_id = require(conversation_id, "conversation_id")
        body: dict[str, Any] = {"action": require(action, "action")}
        if mode is not None:
            body["mode"] = mode
        if text is not None:
            body["text"] = text
        if turn_id is not None:
            body["turn_id"] = turn_id
        if surface is not None:
            body["surface"] = surface
        params: dict[str, Any] | None = None
        if owner_id:
            body["owner_id"] = owner_id
            params = {"owner_id": owner_id}
        return await self._call(
            "POST", f"{_BASE}/{conversation_id}/control",
            params=params,
            json=body,
            resource="conversation",
        )

    async def stream_events(
        self,
        conversation_id: str,
        *,
        after: str | None = None,
        last_event_id: str | None = None,
        owner_id: str | None = None,
        timeout: float = 300.0,
        stop_on_revocation: bool = True,
    ) -> AsyncIterator[SSEFrame]:
        """Channel B Zero-Trust live SSE stream for one conversation.

        Forwards the HMAC-bound cursor via ``Last-Event-ID`` (or ``after``
        query parameter), passes ``owner_id`` for shared threads, and stops
        immediately upon ``access_revoked`` / ``session_revoked``.
        """
        conversation_id = require(conversation_id, "conversation_id")
        params: dict[str, Any] = {}
        if after:
            params["after"] = after
        if owner_id:
            params["owner_id"] = owner_id
        async for frame in self._stream_sse(
            f"{_BASE}/{conversation_id}/events",
            params=params or None,
            last_event_id=last_event_id,
            timeout=timeout,
            resource="conversation",
            stop_on_revocation=stop_on_revocation,
        ):
            yield frame

    async def create(self, *, title: str = "") -> dict:
        """Start a fresh thread and make it live.

        The previous thread is archived, not dropped. Leave ``title`` empty
        and the thread names itself from what is said in it.
        """
        return await self._call(
            "POST", _BASE, json={"title": title}, resource="conversation")

    async def activate(self, conversation_id: str) -> dict:
        """Make an existing thread the live one on every surface.

        The thread currently live is archived first, so switching never costs
        a conversation.
        """
        conversation_id = require(conversation_id, "conversation_id")
        return await self._call(
            "POST", f"{_BASE}/{conversation_id}/activate",
            resource="conversation")

    async def update(self, conversation_id: str, *,
                     title: str | None = None,
                     pinned: bool | None = None,
                     archived: bool | None = None) -> dict:
        """Change what a person is allowed to change by hand.

        Passing ``title`` marks the thread as human-named, which stops the
        automatic namer from ever overwriting it. Omitted fields are left
        untouched rather than reset — a partial edit must not silently
        unpin a thread.
        """
        conversation_id = require(conversation_id, "conversation_id")
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
            body["title_generated"] = False
        if pinned is not None:
            body["pinned"] = pinned
        if archived is not None:
            body["archived"] = archived
        if not body:
            raise ValueError(
                "update() needs at least one of title / pinned / archived")
        return await self._call(
            "PATCH", f"{_BASE}/{conversation_id}", json=body,
            resource="conversation")

    async def delete(self, conversation_id: str) -> dict:
        """Erase one thread for good.

        If it was the live thread, the gateway also clears the running chat
        record and opens a replacement — otherwise the user would keep
        talking into a conversation that no longer exists. The response says
        which case it was (``was_active``, ``new_active_id``), so a caller can
        report what actually happened instead of assuming.
        """
        conversation_id = require(conversation_id, "conversation_id")
        return await self._call(
            "DELETE", f"{_BASE}/{conversation_id}", resource="conversation")
