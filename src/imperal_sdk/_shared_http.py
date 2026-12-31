# Copyright (c) 2026 Imperal, Inc.
# Licensed under the AGPL-3.0 License.
"""ONE shared HTTP connection pool per process (2026-07-19).

The SDK runs IN-PROCESS inside the kernel worker: every per-call
``async with httpx.AsyncClient(...)`` in billing/store/secrets/cache/
skeleton/notify opened and tore down a fresh TCP (+TLS) connection toward
the auth gateway — multiplied per entity in bulk turns (live 2026-07-19:
a 149-task bulk delete drove the gateway latency-saturated and the 5s
secrets timeout produced SecretVaultUnavailable failures mid-action).
One keepalive pool per process bounds the churn; it is the SDK twin of
the kernel's ``core/http.py``.

Usage — swap the context-manager line ONLY, bodies untouched:

    from imperal_sdk._shared_http import shared_http

    async with shared_http() as client:            # httpx-default 5s budget
        resp = await client.get(url, timeout=10)   # per-request overrides win

``shared_http`` yields a per-request-timeout view over the ONE process-wide
client; exiting the block never closes the pool. ``ctx.http`` (the
user-facing egress client) deliberately stays per-call: ``max_redirects``
is a client-level httpx option configured per instance there, and its
contract tests pin the constructor kwargs.

Note for tests: monkeypatch the importing module's ``shared_http`` symbol
with any async-context-manager factory (the same shape the old
``httpx.AsyncClient`` fakes had), or call ``reset()`` between loops.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

import httpx

log = logging.getLogger(__name__)

_client: Optional[httpx.AsyncClient] = None
_client_loop: Optional[asyncio.AbstractEventLoop] = None
_lane_clients: dict[str, tuple[httpx.AsyncClient, Optional[asyncio.AbstractEventLoop]]] = {}

# httpx's own default (5s everywhere) — bare ``AsyncClient()`` call sites
# keep byte-identical latency budgets; explicit per-request timeouts at the
# call sites always override (federal cap for ctx-level long-runs is 180s).
_DEFAULT_TIMEOUT = httpx.Timeout(5.0)
_LIMITS = httpx.Limits(
    max_connections=50,
    max_keepalive_connections=10,
    keepalive_expiry=30.0,
)

# Per-lane connection budgets (Master Spec v1.1 §3.2) so background/data
# transfers never starve control or interactive traffic.
_LANE_LIMITS: dict[str, httpx.Limits] = {
    "control": httpx.Limits(max_connections=32, max_keepalive_connections=12, keepalive_expiry=30.0),
    "interactive": httpx.Limits(max_connections=32, max_keepalive_connections=12, keepalive_expiry=30.0),
    "data": httpx.Limits(max_connections=20, max_keepalive_connections=8, keepalive_expiry=30.0),
    "background": httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=15.0),
}


def _retire_client(
    old_client: Optional[httpx.AsyncClient],
    old_loop: Optional[asyncio.AbstractEventLoop],
) -> None:
    """Best-effort close of a superseded AsyncClient to prevent socket/FD leaks.

    When an event loop changes (pytest-asyncio, Celery worker, asyncio.run),
    the previous client must not be silently dropped with live keep-alive
    sockets. If the old loop is still running, schedule ``aclose()`` there;
    otherwise silently detach without raising on a closed loop.
    """
    if old_client is None or old_client.is_closed:
        return

    async def _safe_close(c: httpx.AsyncClient) -> None:
        try:
            await c.aclose()
        except Exception as exc:  # noqa: BLE001
            log.debug("_shared_http._retire_client: %s", exc)

    try:
        if old_loop is not None and not old_loop.is_closed() and old_loop.is_running():
            old_loop.call_soon_threadsafe(old_loop.create_task, _safe_close(old_client))
            return
    except Exception as exc:  # noqa: BLE001
        log.debug("_shared_http._retire_client (old loop): %s", exc)

    try:
        cur_loop = asyncio.get_running_loop()
        if not cur_loop.is_closed() and cur_loop.is_running():
            cur_loop.create_task(_safe_close(old_client))
            return
    except RuntimeError:
        pass
    except Exception as exc:  # noqa: BLE001
        log.debug("_shared_http._retire_client (cur loop): %s", exc)

    # No running loop can await aclose(); mark transport closed if supported
    # so httpx doesn't emit unclosed-client warnings or leak handles.
    try:
        old_client._state = httpx._client.ClientState.CLOSED  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def get_shared_client(lane: Optional[str] = None) -> httpx.AsyncClient:
    """Lazy per-process singleton ``httpx.AsyncClient`` (keepalive pool).

    When ``lane`` is one of the 4 canonical transport lanes (``control``,
    ``interactive``, ``data``, ``background``), returns an isolated pool with
    that lane's dedicated connection budget so bulk/background traffic never
    starves control/interactive traffic (Master Spec v1.1 §3.2).

    Runtime-agnostic transport guard:
    Pytest-asyncio, Celery workers, and one-off ``asyncio.run`` scripts spin
    fresh event loops or invoke handlers in auxiliary threads.
    A loop change or closed loop transparently retires the old client and
    rebuilds a fresh one without leaking sockets.
    """
    global _client, _client_loop
    try:
        loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if lane is not None:
        lane_key = str(lane).strip().lower()
        limits = _LANE_LIMITS.get(lane_key)
        if limits is not None:
            entry = _lane_clients.get(lane_key)
            cur_client, cur_loop = entry if entry is not None else (None, None)
            needs_rebuild = False
            if cur_client is None or cur_client.is_closed:
                needs_rebuild = True
            elif loop is not None:
                if cur_loop is None or cur_loop.is_closed() or loop is not cur_loop:
                    needs_rebuild = True
            if needs_rebuild:
                new_client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, limits=limits)
                _lane_clients[lane_key] = (new_client, loop)
                _retire_client(cur_client, cur_loop)
                return new_client
            return cur_client  # type: ignore[return-value]

    needs_rebuild = False
    if _client is None or _client.is_closed:
        needs_rebuild = True
    elif loop is not None:
        if _client_loop is None or _client_loop.is_closed() or loop is not _client_loop:
            needs_rebuild = True

    if needs_rebuild:
        old_client, old_loop = _client, _client_loop
        _client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, limits=_LIMITS)
        _client_loop = loop
        _retire_client(old_client, old_loop)
    return _client


class _TimeoutView:
    """Per-request-timeout view over the shared client. Never closes
    anything; only defaults ``timeout=`` per request so migrated call sites
    keep their original latency budgets."""

    __slots__ = ("_c", "_t")

    def __init__(self, c: httpx.AsyncClient, timeout) -> None:
        self._c = c
        self._t = timeout

    def _kw(self, kw: dict) -> dict:
        kw.setdefault("timeout", self._t)
        return kw

    async def get(self, url, **kw):
        return await self._c.get(url, **self._kw(kw))

    async def post(self, url, **kw):
        return await self._c.post(url, **self._kw(kw))

    async def put(self, url, **kw):
        return await self._c.put(url, **self._kw(kw))

    async def patch(self, url, **kw):
        return await self._c.patch(url, **self._kw(kw))

    async def delete(self, url, **kw):
        return await self._c.delete(url, **self._kw(kw))

    async def request(self, method, url, **kw):
        return await self._c.request(method, url, **self._kw(kw))

    def stream(self, method, url, **kw):
        """Return an async streaming context manager using the shared pool."""
        return self._c.stream(method, url, **self._kw(kw))


@asynccontextmanager
async def shared_http(timeout=None, *, lane: Optional[str] = None) -> AsyncIterator[_TimeoutView]:
    """Drop-in replacement for ``async with httpx.AsyncClient(...)`` that
    reuses the process-wide (or per-lane) keepalive pool. Exiting the block is
    a no-op — the pool stays warm."""
    yield _TimeoutView(
        get_shared_client(lane=lane),
        timeout if timeout is not None else _DEFAULT_TIMEOUT,
    )


async def aclose() -> None:
    """Graceful drain of keepalive sockets (default + all lane pools). Never raises."""
    global _client, _client_loop
    clients_to_close: list[httpx.AsyncClient] = []
    if _client is not None:
        clients_to_close.append(_client)
    _client = None
    _client_loop = None
    for c, _ in _lane_clients.values():
        if c is not None:
            clients_to_close.append(c)
    _lane_clients.clear()
    for old_client in clients_to_close:
        try:
            await old_client.aclose()
        except Exception as exc:  # noqa: BLE001
            log.debug("_shared_http.aclose: %s", exc)


def reset() -> None:
    """Test hook: retire and drop the singletons so the next call rebuilds them."""
    global _client, _client_loop
    old_client, old_loop = _client, _client_loop
    _client = None
    _client_loop = None
    _retire_client(old_client, old_loop)
    lane_snapshot = list(_lane_clients.values())
    _lane_clients.clear()
    for lc, ll in lane_snapshot:
        _retire_client(lc, ll)
