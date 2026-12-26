# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Tests for ``ctx.collab``, ``ctx.realtime``, ETag/304 conditional reads,
and Zero-Trust SSE streaming in ``imperal-sdk`` (6.19.6).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from imperal_sdk import (
    CollabClient,
    ConditionalResult,
    Context,
    REALTIME_SCOPES,
    RealtimeClient,
    SSEFrame,
    ZERO_TRUST_REVOCATION_EVENTS,
    normalize_event_scopes,
)
from imperal_sdk import _gateway
from imperal_sdk.conversations.client import ConversationsClient
from imperal_sdk.errors import AuthError
from imperal_sdk.types.identity import UserContext

GW = "http://auth-gw.internal:8085"
TOKEN = "svc-test-token"
UID = "imp_u_OWNER"
VIEWER = "imp_u_VIEWER"


class _StreamResponse:
    def __init__(
        self,
        lines: list[str],
        *,
        status_code: int = 200,
        body: bytes = b"",
    ):
        self.status_code = status_code
        self._lines = lines
        self._body = body
        self.text = body.decode("utf-8", errors="replace")

    async def aread(self) -> bytes:
        return self._body

    def json(self) -> Any:
        import json as _json
        return _json.loads(self.text)

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FullRecorder:
    """Captures standard HTTP calls and streaming SSE calls."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.responses: dict[tuple[str, str], httpx.Response] = {}
        self.stream_responses: dict[str, _StreamResponse] = {}
        self.default = httpx.Response(200, json={"ok": True})

    def program(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ):
        if status == 304:
            self.responses[(method, path)] = httpx.Response(304, headers=headers or {})
        else:
            self.responses[(method, path)] = httpx.Response(
                status, json=json_body, headers=headers or {}
            )

    def program_stream(
        self,
        path: str,
        lines: list[str],
        *,
        status_code: int = 200,
        body: bytes = b"",
    ):
        self.stream_responses[path] = _StreamResponse(
            lines, status_code=status_code, body=body
        )

    async def _request(self, method: str, url: str, **kw):
        req = httpx.Request(
            method,
            url,
            headers=kw.get("headers") or {},
            json=kw.get("json"),
            params=kw.get("params"),
        )
        self.requests.append(req)
        return self.responses.get((method, req.url.path), self.default)

    @asynccontextmanager
    async def _stream(self, method: str, url: str, **kw):
        req = httpx.Request(
            method,
            url,
            headers=kw.get("headers") or {},
            params=kw.get("params"),
        )
        self.requests.append(req)
        yield self.stream_responses.get(req.url.path, _StreamResponse([]))

    @property
    def last(self) -> httpx.Request:
        assert self.requests, "no request recorded"
        return self.requests[-1]


@pytest.fixture
def gw(monkeypatch) -> _FullRecorder:
    rec = _FullRecorder()

    class _Client:
        async def request(self, method, url, **kw):
            return await rec._request(method, url, **kw)

        def stream(self, method, url, **kw):
            return rec._stream(method, url, **kw)

    @asynccontextmanager
    async def _fake_pool(*a, **kw):
        yield _Client()

    monkeypatch.setattr(_gateway, "shared_http", _fake_pool)
    return rec


def _mk(cls, user_id: str = UID):
    return cls(
        gateway_url=GW,
        service_token=TOKEN,
        user_id=user_id,
        extension_id="test-ext",
        tenant_id="t1",
    )


# ── Scope normalization ─────────────────────────────────────────────────── #


def test_normalize_event_scopes_aliases_and_dedup():
    assert normalize_event_scopes(None) == ()
    assert normalize_event_scopes("chat, share, agent, conversation") == (
        "conversation",
        "collab",
        "agents",
    )
    assert normalize_event_scopes(["tasks,files", "presence", "billing"]) == (
        "tasks",
        "files",
        "collab",
        "billing",
    )
    assert "conversation" in REALTIME_SCOPES
    assert "collab" in REALTIME_SCOPES
    assert "agents" in REALTIME_SCOPES


def test_normalize_event_scopes_rejects_unknown():
    with pytest.raises(ValueError, match="unknown realtime scope"):
        normalize_event_scopes(["conversation", "secret_admin_scope"])


# ── CollabClient ────────────────────────────────────────────────────────── #


@pytest.mark.asyncio
async def test_collab_shares_and_presence_routes(gw: _FullRecorder):
    c = _mk(CollabClient)

    await c.list_shares(direction="outgoing", resource_type="project", resource_id="prj_1")
    assert (gw.last.method, gw.last.url.path) == ("GET", "/v1/shares")
    assert gw.last.url.params["direction"] == "outgoing"
    assert gw.last.url.params["resource_type"] == "project"
    assert gw.last.url.params["resource_id"] == "prj_1"

    await c.create_share(
        resource_type="project",
        resource_id="prj_1",
        grantee_kind="user",
        grantee_id=VIEWER,
        right="write",
        resource_label="Alpha",
    )
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/shares")

    await c.update_share("sh_1", right="admin")
    assert (gw.last.method, gw.last.url.path) == ("PATCH", "/v1/shares/sh_1")

    with pytest.raises(ValueError):
        await c.update_share("sh_1")

    await c.revoke_share("sh_1")
    assert (gw.last.method, gw.last.url.path) == ("DELETE", "/v1/shares/sh_1")

    await c.accept_share("sh_1")
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/shares/sh_1/accept")

    await c.decline_share("sh_1")
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/shares/sh_1/decline")

    await c.create_share_link("sh_1", payload={"ttl_hours": 24})
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/shares/sh_1/link")

    await c.open_share("sh_1")
    assert (gw.last.method, gw.last.url.path) == ("GET", "/v1/shares/sh_1/open")

    await c.resend_share("sh_1")
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/shares/sh_1/resend")

    await c.shared_with_me(resource_type="conversation")
    assert (gw.last.method, gw.last.url.path) == ("GET", "/v1/shared-with-me")
    assert gw.last.url.params["resource_type"] == "conversation"

    await c.heartbeat(resource_type="conversation", resource_id="conv_1", status="steering", surface="desktop")
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/presence/heartbeat")

    await c.presence("conversation", "conv_1")
    assert (gw.last.method, gw.last.url.path) == ("GET", "/v1/presence/conversation/conv_1")


@pytest.mark.asyncio
async def test_collab_shared_with_me_conditional_etag_304(gw: _FullRecorder):
    c = _mk(CollabClient, user_id=VIEWER)
    gw.program(
        "GET",
        "/v1/shared-with-me",
        json_body={"items": [{"share_id": "sh_1"}]},
        status=200,
        headers={"ETag": '"etag-v1"'},
    )
    first = await c.shared_with_me_conditional()
    assert isinstance(first, ConditionalResult)
    assert first.not_modified is False
    assert first.etag == '"etag-v1"'
    assert first.data == {"items": [{"share_id": "sh_1"}]}

    gw.program("GET", "/v1/shared-with-me", status=304, headers={"ETag": '"etag-v1"'})
    second = await c.shared_with_me_conditional(if_none_match='"etag-v1"')
    assert second.not_modified is True
    assert second.data is None
    assert gw.last.headers["If-None-Match"] == '"etag-v1"'


# ── ConversationsClient (ETag + shared + steer/control + Channel B SSE) ── #


@pytest.mark.asyncio
async def test_conversations_delta_conditional_shared_steer_control(gw: _FullRecorder):
    c = _mk(ConversationsClient, user_id=VIEWER)

    gw.program("GET", "/v1/conversations", status=304, headers={"ETag": '"c-1"'})
    res = await c.list_conditional(project_id="prj_1", owner_id=UID, if_none_match='"c-1"')
    assert res.not_modified is True
    assert gw.last.url.params["project_id"] == "prj_1"
    assert gw.last.url.params["owner_id"] == UID
    assert gw.last.headers["If-None-Match"] == '"c-1"'

    await c.shared(limit=25)
    assert (gw.last.method, gw.last.url.path) == ("GET", "/v1/conversations/shared")

    gw.program(
        "GET",
        "/v1/conversations/conv_9/messages",
        json_body={"messages": [{"seq": 11}]},
        headers={"ETag": '"m-11"'},
    )
    msg_res = await c.messages_conditional("conv_9", after_seq=10, owner_id=UID)
    assert msg_res.not_modified is False
    assert msg_res.etag == '"m-11"'
    assert gw.last.url.params["after_seq"] == "10"
    assert gw.last.url.params["owner_id"] == UID

    await c.steer("conv_9", text="continue", owner_id=UID)
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/conversations/conv_9/steer")
    assert gw.last.url.params["owner_id"] == UID

    await c.control("conv_9", action="stop", surface="ios", owner_id=UID)
    assert (gw.last.method, gw.last.url.path) == ("POST", "/v1/conversations/conv_9/control")
    assert gw.last.url.params["owner_id"] == UID


@pytest.mark.asyncio
async def test_conversations_stream_events_stops_on_zero_trust_revocation(gw: _FullRecorder):
    c = _mk(ConversationsClient, user_id=VIEWER)
    gw.program_stream(
        "/v1/conversations/conv_9/events",
        [
            "id: 100-0.sig1",
            "event: message",
            'data: {"seq": 100, "text": "hello"}',
            "",
            "id: 101-0.sig2",
            "event: access_revoked",
            'data: {"reason": "share_revoked"}',
            "",
            "id: 102-0.sig3",
            "event: message",
            'data: {"seq": 102, "text": "must not be yielded"}',
            "",
        ],
    )
    frames: list[SSEFrame] = []
    async for frame in c.stream_events("conv_9", owner_id=UID, last_event_id="99-0.sig0"):
        frames.append(frame)

    assert len(frames) == 2
    assert frames[0].event == "message"
    assert frames[0].data == {"seq": 100, "text": "hello"}
    assert frames[1].event == "access_revoked"
    assert frames[1].is_revocation is True
    assert "access_revoked" in ZERO_TRUST_REVOCATION_EVENTS
    # Header-only auth & cursor; never leak credentials into query string
    assert gw.last.headers["Last-Event-ID"] == "99-0.sig0"
    assert gw.last.headers["X-Service-Token"] == TOKEN
    assert gw.last.headers["X-Acting-User"] == VIEWER
    assert "token" not in str(gw.last.url)


# ── RealtimeClient (Channel A + Agent Session Zero-Trust SSE) ───────────── #


@pytest.mark.asyncio
async def test_realtime_contract_and_channel_a_scoped_stream(gw: _FullRecorder):
    r = _mk(RealtimeClient, user_id=VIEWER)
    gw.program("GET", "/v1/events/contract", json_body={"version": "v1"})
    doc = await r.contract()
    assert doc == {"version": "v1"}
    assert gw.last.url.path == "/v1/events/contract"

    gw.program_stream(
        "/v1/events/stream",
        [
            "id: 500-0.hmac",
            "event: share.updated",
            'data: {"share_id": "sh_1"}',
            "",
            "event: session_revoked",
            'data: {"reason": "logout"}',
            "",
            "event: message",
            'data: {"ignored": true}',
            "",
        ],
    )
    frames = [
        f
        async for f in r.stream_account_events(
            scopes=("chat", "collab", "agent"),
            last_event_id="499-0.hmac",
        )
    ]
    assert [f.event for f in frames] == ["share.updated", "session_revoked"]
    assert gw.last.url.params["scopes"] == "conversation,collab,agents"
    assert gw.last.headers["Last-Event-ID"] == "499-0.hmac"
    assert gw.last.headers["Accept"] == "text/event-stream"


@pytest.mark.asyncio
async def test_realtime_agent_session_stream_auth_error_and_params(gw: _FullRecorder):
    r = _mk(RealtimeClient, user_id=VIEWER)
    gw.program_stream(
        "/v1/agent/sessions/sess_1/stream",
        [],
        status_code=403,
        body=b'{"detail": "share_revoked"}',
    )
    with pytest.raises(AuthError, match="share_revoked"):
        async for _ in r.stream_agent_session(
            "sess_1",
            owner_id=UID,
            project_id="prj_1",
            last_event_id="10-0.sig",
        ):
            pass
    assert gw.last.url.params["owner_id"] == UID
    assert gw.last.url.params["project_id"] == "prj_1"
    assert gw.last.headers["Last-Event-ID"] == "10-0.sig"


# ── Context wiring ──────────────────────────────────────────────────────── #


def test_context_exposes_collab_and_realtime_namespaces():
    ctx = Context(
        user=UserContext(
            imperal_id=UID,
            email="owner@imperal.io",
            tenant_id="t1",
            role="user",
        ),
        _gateway_url=GW,
        _service_token=TOKEN,
        _extension_id="test-ext",
    )
    assert isinstance(ctx.collab, CollabClient)
    assert isinstance(ctx.realtime, RealtimeClient)
    assert ctx.collab is ctx.collab
    assert ctx.realtime is ctx.realtime
    assert ctx.collab.user_id == UID
    assert ctx.realtime.user_id == UID
