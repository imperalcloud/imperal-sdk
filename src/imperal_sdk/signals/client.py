"""Imperal SDK · Signals Protocol and In-Process Client.

Allows emitting and subscribing to reactive state signals.
Used by ``ctx.signals.emit(key, value, **metadata)``.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Coroutine

from imperal_sdk._gateway import GatewayClient, raise_for_gateway_status
from imperal_sdk.errors import APIError

log = logging.getLogger("imperal_sdk.signals")


class SignalsClient(GatewayClient):
    """Reactive signal client attached to Context (ctx.signals)."""

    def __init__(
        self,
        gateway_url: str = "",
        service_token: str = "",
        user_id: str = "",
        tenant_id: str = "",
        extension_id: str = "",
    ):
        super().__init__(
            gateway_url=gateway_url,
            service_token=service_token,
            user_id=user_id,
            extension_id=extension_id,
            tenant_id=tenant_id,
        )
        self._local_subscribers: dict[str, list[Callable[[str, Any], Coroutine[Any, Any, None]]]] = {}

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
            if not eff_user or eff_user == "__system__":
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

            try:
                resp = await self._request_raw(
                    "POST",
                    "/api/v1/signals/emit",
                    json=payload,
                    timeout=5.0,
                    acting_user=eff_user,
                    idempotent=False,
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

            if resp.status_code >= 400:
                detail = (resp.text or "")[:300]
                log.warning(
                    "signals.emit rejected (%s) for %r: %s",
                    resp.status_code, signal_key, detail,
                )
                if raise_on_error:
                    raise_for_gateway_status(
                        resp,
                        op=f"Signal emit ({signal_key})",
                        resource=signal_key,
                    )
                return {
                    "ok": False,
                    "key": signal_key,
                    "remote_delivered": False,
                    "status_code": resp.status_code,
                    "error": detail or ("unauthorized" if resp.status_code in (401, 403) else "gateway_error"),
                }

            return {"ok": True, "key": signal_key, "remote_delivered": True}

        return {"ok": True, "key": signal_key}

    def subscribe(self, key: str, callback: Callable[[str, Any], Coroutine[Any, Any, None]]):
        """Subscribe to in-process signal changes (for testing or real-time handlers)."""
        self._local_subscribers.setdefault(str(key), []).append(callback)
