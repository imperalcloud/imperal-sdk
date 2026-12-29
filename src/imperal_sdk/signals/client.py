"""Imperal SDK · Signals Protocol and In-Process Client.

Allows emitting and subscribing to reactive state signals.
Used by ``ctx.signals.emit(key, value, **metadata)``.
"""
from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any, Callable, Coroutine

from imperal_sdk.errors import APIError, AuthError

log = logging.getLogger("imperal_sdk.signals")


class SignalsClient:
    """Reactive signal client attached to Context (ctx.signals)."""

    def __init__(
        self,
        gateway_url: str = "",
        service_token: str = "",
        user_id: str = "",
        tenant_id: str = "",
        extension_id: str = "",
    ):
        self._gateway_url = gateway_url.rstrip("/") if gateway_url else ""
        self._service_token = service_token
        self._user_id = user_id or ""
        self._tenant_id = tenant_id or ""
        self._extension_id = extension_id or ""
        self._local_subscribers: dict[str, list[Callable[[str, Any], Coroutine[Any, Any, None]]]] = {}

    def for_user(self, user_id: str) -> "SignalsClient":
        """Return a copy of this client bound to a different acting-user."""
        uid = (user_id or "").strip()
        if not uid:
            raise ValueError("for_user() needs a non-empty user_id")
        clone = copy.copy(self)
        clone._user_id = uid
        return clone

    def _headers(self, acting_user: str = "") -> dict[str, str]:
        h: dict[str, str] = {}
        if self._service_token:
            h["X-Service-Token"] = self._service_token
        eff_user = (acting_user or self._user_id or "").strip()
        if eff_user:
            h["X-Acting-User"] = eff_user
        if self._tenant_id:
            h["X-Tenant-ID"] = self._tenant_id
        if self._extension_id:
            h["X-Extension-ID"] = self._extension_id
        return h

    async def emit(
        self,
        key: str,
        value: Any,
        *,
        user_id: str = "",
        raise_on_error: bool = False,
        **metadata,
    ) -> dict[str, Any]:
        """Emit a reactive state change for a key.

        Notifies any local in-process subscribers and broadcasts to the
        Imperal reactive event bus via Auth Gateway ``POST /api/v1/signals/emit``
        using ``X-Service-Token`` and mandatory ``X-Acting-User`` headers.
        """
        signal_key = str(key).strip()
        if not signal_key:
            raise ValueError("signal key must be a non-empty string")

        payload = {
            "key": signal_key,
            "value": value,
            "metadata": metadata,
        }

        # Dispatch locally if subscribers exist in-process
        callbacks = self._local_subscribers.get(signal_key, [])
        for cb in callbacks:
            try:
                res = cb(signal_key, value)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                log.warning("signals.emit local subscriber failed for %r: %s", signal_key, exc)

        # If gateway is configured, post to signals endpoint with mandatory X-Acting-User
        if self._gateway_url:
            eff_user = (user_id or self._user_id or "").strip()
            if not eff_user:
                msg = (
                    f"signals.emit({signal_key!r}): X-Acting-User is required by gateway "
                    "but SignalsClient has no user_id bound"
                )
                log.warning(msg)
                if raise_on_error:
                    raise ValueError(msg)
                return {
                    "ok": False,
                    "key": signal_key,
                    "remote_delivered": False,
                    "error": "missing_acting_user",
                }

            from imperal_sdk._shared_http import shared_http

            headers = self._headers(acting_user=eff_user)
            try:
                async with shared_http() as client:
                    resp = await client.post(
                        f"{self._gateway_url}/api/v1/signals/emit",
                        json=payload,
                        headers=headers,
                        timeout=5.0,
                    )
            except Exception as exc:
                log.warning("signals.emit remote post failed for %r: %s", signal_key, exc)
                if raise_on_error:
                    raise APIError(f"Signal emit failed: {exc}", 0) from exc
                return {
                    "ok": False,
                    "key": signal_key,
                    "remote_delivered": False,
                    "error": str(exc),
                }

            if resp.status_code in (401, 403):
                detail = (resp.text or "")[:300]
                log.warning(
                    "signals.emit auth rejected (%s) for %r: %s",
                    resp.status_code, signal_key, detail,
                )
                if raise_on_error:
                    raise AuthError(f"Signal emit unauthorized ({resp.status_code}): {detail}")
                return {
                    "ok": False,
                    "key": signal_key,
                    "remote_delivered": False,
                    "status_code": resp.status_code,
                    "error": detail or "unauthorized",
                }

            if resp.status_code >= 400:
                detail = (resp.text or "")[:300]
                log.warning(
                    "signals.emit rejected (%s) for %r: %s",
                    resp.status_code, signal_key, detail,
                )
                if raise_on_error:
                    raise APIError(
                        f"Signal emit failed ({resp.status_code}): {detail}",
                        resp.status_code,
                    )
                return {
                    "ok": False,
                    "key": signal_key,
                    "remote_delivered": False,
                    "status_code": resp.status_code,
                    "error": detail or "gateway_error",
                }

            return {"ok": True, "key": signal_key, "remote_delivered": True}

        return {"ok": True, "key": signal_key}

    def subscribe(self, key: str, callback: Callable[[str, Any], Coroutine[Any, Any, None]]):
        """Subscribe to in-process signal changes (for testing or real-time handlers)."""
        self._local_subscribers.setdefault(str(key), []).append(callback)
