# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Notify client — POSTs notifications to Auth GW `/v1/internal/notify`.

Two invocation styles are both supported for historical reasons:

- ``await ctx.notify("message", priority="high")`` — preferred, used by every
  production extension (microsoft-ads, meta-ads, google-ads, mail, ...).
- ``await ctx.notify.send("message", channel="in_app")`` — alias for callers
  that prefer the named method (documentation / tests have historically shown
  both). Forwarded to ``__call__``.

Session 30 audit (2026-04-18): the Protocol previously declared only ``send``
while the concrete client implemented only ``__call__``. Extensions got lucky
because they called the instance directly, but ``ctx.notify.send(...)`` crashed
at runtime. We now expose both methods on the client, update the Protocol,
and keep the wire shape identical.
"""
from __future__ import annotations

import httpx

from imperal_sdk._shared_http import shared_http


class NotifyClient:
    def __init__(self, gateway_url: str, auth_token: str = "", user_id: str = "",
                 service_token: str = "", extension_id: str = "",
                 tenant_id: str = "default"):
        self._gateway_url = gateway_url.rstrip("/")
        self._service_token = service_token or auth_token
        self._auth_token = auth_token or service_token
        self._user_id = user_id
        self._extension_id = extension_id
        self._tenant_id = tenant_id

    def _headers(self) -> dict[str, str]:
        """Build canonical Gateway headers (P2-1: X-Service-Token + X-Acting-User)."""
        headers: dict[str, str] = {}
        if self._service_token:
            headers["X-Service-Token"] = self._service_token
        if self._user_id:
            headers["X-Acting-User"] = self._user_id
        if self._extension_id:
            headers["X-Extension-ID"] = self._extension_id
        if self._tenant_id:
            headers["X-Tenant-ID"] = self._tenant_id
        return headers

    def for_user(self, user_id: str) -> "NotifyClient":
        """Return a copy of this client bound to a different acting-user.

        Mirrors ``SecretClient.for_user`` / ``StoreClient.for_user`` so every
        per-user client re-scopes the same way.

        WHY THIS EXISTS: ``ctx.as_user(uid)`` requires SYSTEM context
        (``imperal_id == "__system__"``) and raises ``RuntimeError`` otherwise.
        A WEBHOOK ctx is ``"__webhook__"``, so a webhook that has just resolved
        which user an event belongs to had no supported way to notify them —
        extensions instead rebuilt this client from its private attributes.

            # inside a webhook, once you know whose event this is
            await ctx.notify.for_user(imperal_id)("Your payment went through.")

        Shallow copy: preserves kernel subclasses and bound state without
        coupling to this constructor's signature.
        """
        import copy
        clone = copy.copy(self)
        clone._user_id = user_id
        return clone

    async def __call__(self, message: str, **kwargs) -> None:
        """Send a notification (preferred call-style).

        kwargs are forwarded verbatim to the Auth GW endpoint. Common keys:
        ``priority`` (``"low"``/``"normal"``/``"high"``/``"urgent"``),
        ``channel`` (``"in_app"``/``"email"``/``"telegram"`` …), ``subject``,
        ``body``. The gateway applies per-channel transport rules.
        """
        payload: dict = {"user_id": self._user_id, "message": message}
        if self._extension_id:
            # Attribution for the gateway's per-app notification matrix
            # (Notification Preferences v1). Explicit caller kwargs still win.
            payload["extension_id"] = self._extension_id
        payload.update(kwargs)
        async with shared_http() as client:
            resp = await client.post(
                f"{self._gateway_url}/v1/internal/notify",
                json=payload,
                headers=self._headers(),
                timeout=10,
            )
            if hasattr(resp, "status_code") and isinstance(resp.status_code, int) and resp.status_code >= 400:
                resp.raise_for_status()

    async def send(self, message: str, channel: str = "in_app", **kwargs) -> None:
        """Alias for ``__call__``. Accepts a named ``channel`` parameter.

        Equivalent to ``await ctx.notify(message, channel=channel, **kwargs)``.
        Provided because older documentation / tests use this signature.
        """
        await self(message, channel=channel, **kwargs)
