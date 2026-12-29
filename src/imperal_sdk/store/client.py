# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
from __future__ import annotations
from typing import Any, AsyncIterator
import logging
import re
import httpx

from imperal_sdk._shared_http import shared_http

from imperal_sdk.types.pagination import Page
from imperal_sdk.types.models import Document  # canonical Document dataclass (1.5.25+)
from imperal_sdk.types.store_contracts import ListUsersRequest, ListUsersResponse  # noqa: F401  # ListUsersRequest imported as drift-sentinel per I-SDK-GW-CONTRACT-1
from imperal_sdk.store.exceptions import StoreUnavailable, StoreContractError, StoreConflict

__all__ = ["StoreClient", "Document"]  # re-export Document for legacy imports

_log = logging.getLogger(__name__)
_FORBIDDEN_COLLECTION = re.compile(r"[:\*\?\[\]\s/]")


def _emit_threat_counter(app: str, tenant: str) -> None:
    """Emit SigNoz counter for cross-context bypass attempts.

    I-STORE-THREAT-COUNTER-1 — always 0. Any non-zero firing = real incident.
    Phase 1 stub: structured warning log. Real OTEL counter lands in
    observability activate-phase (see spec §7).
    """
    _log.warning(
        "store.cross_context_bypass_attempt",
        extra={"app_id": app, "tenant_id": tenant},
    )


class StoreClient:
    """Tier 1: Managed document storage via Auth Gateway internal API."""

    def __init__(self, gateway_url: str, auth_token: str = "", extension_id: str = "", user_id: str = "", tenant_id: str = "default", service_token: str = ""):
        self._gateway_url = gateway_url.rstrip("/")
        self._auth_token = auth_token or service_token
        self._extension_id = extension_id
        self._user_id = user_id
        self._tenant_id = tenant_id

    def for_user(self, user_id: str) -> "StoreClient":
        """Return a copy of this client bound to a different acting-user.

        Mirrors ``SecretClient.for_user`` so every per-user client re-scopes the
        same way.

        WHY THIS EXISTS: ``ctx.as_user(uid)`` is the normal way to act on
        another user's data, but it requires SYSTEM context
        (``imperal_id == "__system__"``) and raises ``RuntimeError`` for any
        other identity. A WEBHOOK ctx is ``"__webhook__"`` — a different
        pseudo-identity — so a webhook that has just resolved which user an
        event belongs to could not re-scope at all through the supported API.

        Extensions worked around that by constructing a StoreClient by hand out
        of this client's private attributes (``_gateway_url``, ``_auth_token``,
        ``_extension_id``, ``_tenant_id``) — github-connector, telegram-publisher
        and google-drive-connector all carry a copy of that helper. That is a
        private surface: it cannot be documented honestly (the docs accuracy
        gate rejects private attributes, correctly) and any change to the
        constructor breaks every copy silently.

            # inside a webhook, once you know whose event this is
            user_store = ctx.store.for_user(imperal_id)
            await user_store.create("my_records", {...})

        Shallow copy, matching SecretClient: kernel subclasses that override
        ``_headers`` and any bound state are preserved without coupling to the
        constructor's signature.
        """
        import copy
        clone = copy.copy(self)
        clone._user_id = user_id
        return clone

    def _headers(self) -> dict:
        h = {
            "X-Service-Token": self._auth_token,
            "X-Extension-ID": self._extension_id,
            "X-Tenant-ID": self._tenant_id,
        }
        if self._user_id and self._user_id != "__system__":
            h["X-Acting-User"] = self._user_id
        return h

    def _split_path(self, path: str) -> tuple[str, str]:
        """Split 'collection/doc_id' into (collection, doc_id)."""
        if "/" in path:
            parts = path.split("/", 1)
            return parts[0], parts[1]
        return path, path

    async def create(self, collection: str, data: dict) -> Document:
        async with shared_http() as client:
            resp = await client.post(f"{self._gateway_url}/v1/internal/store", json={"collection": collection, "data": data, "user_id": self._user_id, "extension_id": self._extension_id, "tenant_id": self._tenant_id}, headers=self._headers(), timeout=30)
            resp.raise_for_status()
            r = resp.json()
            return Document(id=r["id"], collection=collection, data=r.get("data", data), created_at=r.get("created_at") or "", updated_at=r.get("updated_at") or "")

    async def get(self, collection: str, doc_id: str | None = None) -> Document | None:
        """Get a document. Supports both get(collection, doc_id) and get('collection/doc_id')."""
        if doc_id is None:
            collection, doc_id = self._split_path(collection)
        async with shared_http() as client:
            resp = await client.get(f"{self._gateway_url}/v1/internal/store/{collection}/{doc_id}", params={"extension_id": self._extension_id, "tenant_id": self._tenant_id}, headers=self._headers(), timeout=30)
            if resp.status_code == 404: return None
            resp.raise_for_status()
            r = resp.json()
            return Document(id=r["id"], collection=collection, data=r.get("data", {}), created_at=r.get("created_at") or "", updated_at=r.get("updated_at") or "", etag=r.get("etag") or "")

    async def set(self, key: str, data: Any) -> Document:
        """Upsert shortcut: set('collection/doc_id', data). Creates or updates."""
        collection, doc_id = self._split_path(key)
        existing = await self.get(collection, doc_id)
        if existing:
            return await self.update(collection, doc_id, data if isinstance(data, dict) else {"value": data})
        return await self.create(collection, data if isinstance(data, dict) else {"value": data})

    async def list(self, prefix: str = "") -> list[Document]:
        """List documents in a collection. Supports list('collection/prefix')."""
        collection, _ = self._split_path(prefix) if "/" in prefix else (prefix, "")
        result = await self.query(collection)
        return result.data

    async def query(self, collection: str, where: dict | None = None, order_by: str | None = None, limit: int = 100) -> Page[Document]:
        async with shared_http() as client:
            resp = await client.post(f"{self._gateway_url}/v1/internal/store/{collection}/query", json={"where": where or {}, "order_by": order_by, "limit": limit, "extension_id": self._extension_id, "user_id": self._user_id, "tenant_id": self._tenant_id}, headers=self._headers(), timeout=30)
            if resp.status_code == 404:
                return Page(data=[], has_more=False)
            resp.raise_for_status()
            raw = resp.json()
            if isinstance(raw, list):
                items = [Document(id=r["id"], collection=collection, data=r.get("data", {}), created_at=r.get("created_at") or "", updated_at=r.get("updated_at") or "") for r in raw]
                return Page(data=items, has_more=False)
            items = [Document(id=r["id"], collection=collection, data=r.get("data", {}), created_at=r.get("created_at") or "", updated_at=r.get("updated_at") or "") for r in raw.get("data", [])]
            return Page(data=items, cursor=raw.get("cursor"), has_more=raw.get("has_more", False), total=raw.get("total"))

    async def update(self, collection: str, doc_id: str, data: dict, if_match: str = "") -> Document:
        """Merge ``data`` into an existing document.

        ``if_match`` turns this into a COMPARE-AND-SET (5.9.20+). Pass the
        ``etag`` you read, and the write only lands if nobody else touched the
        document meanwhile; otherwise :class:`StoreConflict` is raised and
        nothing is overwritten. Without it the write is unconditional — the
        historical behaviour, last writer wins.

        Use it whenever you read, compute, and write back::

            doc = await ctx.store.get("counters", "hits")
            await ctx.store.update(
                "counters", "hits",
                {"n": doc["n"] + 1},
                if_match=doc.etag,
            )

        Without ``if_match`` two concurrent handlers both read n=5, both write
        n=6, and one increment silently disappears.
        """
        payload = {"data": data, "extension_id": self._extension_id, "tenant_id": self._tenant_id}
        if if_match:
            payload["if_match"] = if_match
        async with shared_http() as client:
            resp = await client.patch(f"{self._gateway_url}/v1/internal/store/{collection}/{doc_id}", json=payload, headers=self._headers(), timeout=30)
            if resp.status_code == 409:
                # Refused on purpose: somebody wrote between our read and this
                # call. Surfaced as a typed exception rather than an HTTP error
                # so callers can retry the read-modify-write loop.
                detail = {}
                try:
                    body = resp.json()
                    detail = body.get("detail", body) if isinstance(body, dict) else {}
                except Exception:
                    pass
                raise StoreConflict(
                    doc_id=doc_id,
                    expected_etag=if_match,
                    current_etag=(detail or {}).get("current_etag", ""),
                )
            resp.raise_for_status()
            r = resp.json()
            return Document(id=r["id"], collection=collection, data=r.get("data", data), created_at=r.get("created_at") or "", updated_at=r.get("updated_at") or "", etag=r.get("etag") or "")

    async def delete(self, collection: str, doc_id: str) -> bool:
        async with shared_http() as client:
            resp = await client.delete(f"{self._gateway_url}/v1/internal/store/{collection}/{doc_id}", params={"extension_id": self._extension_id, "tenant_id": self._tenant_id}, headers=self._headers(), timeout=30)
            return resp.status_code == 200

    async def count(self, collection: str, where: dict | None = None) -> int:
        async with shared_http() as client:
            resp = await client.post(f"{self._gateway_url}/v1/internal/store/{collection}/count", json={"where": where or {}, "extension_id": self._extension_id, "user_id": self._user_id, "tenant_id": self._tenant_id}, headers=self._headers(), timeout=30)
            if resp.status_code == 404:
                return 0
            resp.raise_for_status()
            return resp.json().get("count", 0)

    async def list_users(
        self,
        collection: str,
        *,
        page_size: int = 500,
    ) -> AsyncIterator[str]:
        """Yield user_ids with records in this extension's collection.

        System-context only. Use with ``ctx.as_user(uid)`` for per-user fan-out:

            async for uid in ctx.store.list_users("wt_monitors"):
                user_ctx = ctx.as_user(uid)
                monitors = await user_ctx.store.query(
                    "wt_monitors", where={"enabled": True})
                for m in monitors.data:
                    await check_monitor(user_ctx, m)

        Invariants: I-LIST-USERS-1 (system-context guard),
                    I-LIST-USERS-4 (cursor pagination).

        Raises:
            RuntimeError: caller is not system-context.
            StoreUnavailable: Auth Gateway unreachable.
            ValueError: forbidden chars in collection or invalid page_size.
        """
        if self._user_id != "__system__":
            _emit_threat_counter(app=self._extension_id, tenant=self._tenant_id)
            raise RuntimeError(
                "ctx.store.list_users() requires system context "
                f"(got user_id={self._user_id!r}); "
                "intended for @ext.schedule / @ext.signal handlers."
            )
        if _FORBIDDEN_COLLECTION.search(collection):
            raise ValueError(f"forbidden chars in collection: {collection!r}")
        if not (1 <= page_size <= 10000):
            raise ValueError(f"page_size must be 1..10000, got {page_size}")

        cursor: str | None = None
        async with shared_http() as client:
            while True:
                resp = await client.get(
                    f"{self._gateway_url}/v1/internal/store/{collection}/list_users",
                    params={
                        "extension_id": self._extension_id,
                        "tenant_id": self._tenant_id,
                        "cursor": cursor or "0",
                        "limit": page_size,
                    },
                    headers=self._headers(),
                    timeout=30,
                )
                if resp.status_code in (502, 503, 504):
                    raise StoreUnavailable(retry_after=30)
                resp.raise_for_status()
                try:
                    parsed = ListUsersResponse.model_validate_json(resp.text)
                except Exception as e:
                    raise StoreContractError(
                        f"invalid ListUsersResponse from Auth GW: {e}") from e
                for uid in parsed.user_ids:
                    yield uid
                if parsed.next_cursor is None:
                    return
                cursor = parsed.next_cursor

    async def query_all(
        self,
        collection: str,
        *,
        limit: int = 500,
    ) -> list[Document]:
        """Return ALL documents in collection across all users.

        System-context only. Returns list[Document] in a single HTTP call —
        use for bulk fan-out when ``ctx.store.list_users()`` + ``ctx.as_user()``
        would cause N+1 HTTP inefficiency (e.g. event_poller that reads every
        account per tick).

        ``Document.user_id`` is populated from the store row so callers can
        dispatch per-user work without a second round-trip.

        Invariants: I-LIST-USERS-1 (system-context guard — reused for query_all).

        Raises:
            RuntimeError: caller is not system-context.
            StoreUnavailable: Auth Gateway unreachable.
            ValueError: forbidden chars in collection or invalid limit.
        """
        if self._user_id != "__system__":
            _emit_threat_counter(app=self._extension_id, tenant=self._tenant_id)
            raise RuntimeError(
                "ctx.store.query_all() requires system context "
                f"(got user_id={self._user_id!r})."
            )
        if _FORBIDDEN_COLLECTION.search(collection):
            raise ValueError(f"forbidden chars in collection: {collection!r}")
        if not (1 <= limit <= 10000):
            raise ValueError(f"limit must be 1..10000, got {limit}")

        async with shared_http() as client:
            resp = await client.get(
                f"{self._gateway_url}/v1/internal/store/{collection}/all",
                params={
                    "extension_id": self._extension_id,
                    "tenant_id": self._tenant_id,
                    "limit": limit,
                },
                headers=self._headers(),
                timeout=30,
            )
            if resp.status_code in (502, 503, 504):
                raise StoreUnavailable(retry_after=30)
            resp.raise_for_status()
            docs = resp.json() or []
            return [
                Document(
                    id=d["id"],
                    collection=collection,
                    data=d.get("data", {}),
                    created_at=d.get("created_at") or "",
                    updated_at=d.get("updated_at") or "",
                    user_id=d.get("user_id") or "",
                )
                for d in docs
            ]
