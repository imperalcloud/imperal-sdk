# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Tests for AIClient acting_user / X-Acting-User billing attribution (H.2)."""
from __future__ import annotations

from contextlib import asynccontextmanager

import httpx
import pytest

from imperal_sdk.ai import client as ai_client_mod
from imperal_sdk.ai.client import AIClient


class _Recorder:
    def __init__(self):
        self.calls: list[dict] = []

    async def post(self, url: str, *, json=None, headers=None, timeout=None):
        req = httpx.Request("POST", url, json=json, headers=headers or {})
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        return httpx.Response(200, json={"text": "ok", "model": json.get("model", "")}, request=req)


@pytest.fixture
def ai_http(monkeypatch) -> _Recorder:
    rec = _Recorder()

    @asynccontextmanager
    async def _fake_http(*args, **kwargs):
        yield rec

    monkeypatch.setattr(ai_client_mod, "shared_http", _fake_http)
    return rec


@pytest.mark.asyncio
async def test_ai_client_sends_acting_user_header(ai_http: _Recorder):
    client = AIClient(
        gateway_url="http://gw.test",
        service_token="svc-secret",
        extension_id="mail",
        acting_user="imp_u_123",
    )
    res = await client.complete("hello")
    assert res.text == "ok"
    headers = ai_http.calls[-1]["headers"]
    assert headers["X-Service-Token"] == "svc-secret"
    assert headers["X-Acting-User"] == "imp_u_123"


@pytest.mark.asyncio
async def test_ai_client_omits_empty_acting_user_header(ai_http: _Recorder):
    client = AIClient(
        gateway_url="http://gw.test",
        service_token="svc-secret",
        extension_id="mail",
    )
    await client.complete("hello")
    headers = ai_http.calls[-1]["headers"]
    assert "X-Acting-User" not in headers


@pytest.mark.asyncio
async def test_ai_client_for_user_rebinds_without_mutating(ai_http: _Recorder):
    base = AIClient(
        gateway_url="http://gw.test",
        service_token="svc-secret",
        extension_id="mail",
        acting_user="imp_u_1",
    )
    scoped = base.for_user("imp_u_2")
    assert scoped is not base
    assert base._acting_user == "imp_u_1"
    assert scoped._acting_user == "imp_u_2"
    await scoped.complete("hi")
    assert ai_http.calls[-1]["headers"]["X-Acting-User"] == "imp_u_2"
