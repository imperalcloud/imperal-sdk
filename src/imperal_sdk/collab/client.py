# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""``ctx.collab`` — Coworking Sharing & Live Presence client.

Matches the Auth Gateway OpenAPI contract 1:1 (``/v1/shares``,
``/v1/shared-with-me``, ``/v1/presence/heartbeat``, ``/v1/presence/{type}/{id}``).
Zero-Trust isolation is preserved on every call: the gateway derives the acting
principal from authenticated headers and verifies live Tenant Vault grants.
"""
from __future__ import annotations

from typing import Any

from imperal_sdk._gateway import ConditionalResult, GatewayClient, require

_SHARES = "/v1/shares"
_SHARED_WITH_ME = "/v1/shared-with-me"
_PRESENCE = "/v1/presence"


class CollabClient(GatewayClient):
    """Manage shares, incoming shared resources, and lightweight live presence."""

    # -- shares ---------------------------------------------------------

    async def list_shares(
        self,
        *,
        direction: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        include_revoked: bool = False,
    ) -> dict:
        """List shares owned by or granted to the acting user."""
        params: dict[str, Any] = {"include_revoked": include_revoked}
        if direction:
            params["direction"] = direction
        if resource_type:
            params["resource_type"] = resource_type
        if resource_id:
            params["resource_id"] = resource_id
        return await self._call(
            "GET",
            "/v1/shares",
            params=params,
            resource="shares",
        )

    async def create_share(
        self,
        *,
        resource_type: str,
        resource_id: str,
        grantee_kind: str,
        grantee_id: str,
        right: str,
        grantee_label: str | None = None,
        resource_label: str | None = None,
        owner_id: str | None = None,
        expires_at: str | None = None,
        constraints: dict[str, Any] | None = None,
    ) -> dict:
        """Create a new share matching Gateway ``NewShare`` schema."""
        body: dict[str, Any] = {
            "resource_type": require(resource_type, "resource_type"),
            "resource_id": require(resource_id, "resource_id"),
            "grantee_kind": require(grantee_kind, "grantee_kind"),
            "grantee_id": require(grantee_id, "grantee_id"),
            "right": require(right, "right"),
        }
        if grantee_label is not None:
            body["grantee_label"] = grantee_label
        if resource_label is not None:
            body["resource_label"] = resource_label
        if owner_id:
            body["owner_id"] = owner_id
        if expires_at is not None:
            body["expires_at"] = expires_at
        if constraints is not None:
            body["constraints"] = constraints
        return await self._call(
            "POST",
            "/v1/shares",
            json=body,
            resource="share",
        )

    async def update_share(
        self,
        share_id: str,
        *,
        right: str | None = None,
        expires_at: str | None = None,
        constraints: dict[str, Any] | None = None,
    ) -> dict:
        """Update share rights/expiry/constraints (Gateway ``PatchShare``)."""
        sid = require(share_id, "share_id")
        body: dict[str, Any] = {}
        if right is not None:
            body["right"] = right
        if expires_at is not None:
            body["expires_at"] = expires_at
        if constraints is not None:
            body["constraints"] = constraints
        if not body:
            raise ValueError(
                "update_share() needs at least one of right / expires_at / constraints"
            )
        return await self._call(
            "PATCH",
            f"/v1/shares/{sid}",
            json=body,
            resource="share",
        )

    async def revoke_share(self, share_id: str) -> dict:
        """Immediately revoke a share (triggers live Zero-Trust stream cutoff)."""
        sid = require(share_id, "share_id")
        return await self._call(
            "DELETE",
            f"/v1/shares/{sid}",
            resource="share",
        )

    async def shared_with_me(
        self,
        *,
        resource_type: str | None = None,
    ) -> dict:
        """List resources shared with the acting user."""
        params: dict[str, Any] = {}
        if resource_type:
            params["resource_type"] = resource_type
        return await self._call(
            "GET",
            "/v1/shared-with-me",
            params=params or None,
            resource="shared_with_me",
        )

    async def shared_with_me_conditional(
        self,
        *,
        resource_type: str | None = None,
        if_none_match: str = "",
    ) -> ConditionalResult:
        """ETag-aware ``GET /v1/shared-with-me`` returning 304 when unchanged."""
        params: dict[str, Any] = {}
        if resource_type:
            params["resource_type"] = resource_type
        return await self._call_conditional(
            "GET",
            "/v1/shared-with-me",
            if_none_match=if_none_match,
            params=params or None,
            resource="shared_with_me",
        )

    async def accept_share(self, share_id: str) -> dict:
        """Accept a pending share invitation."""
        sid = require(share_id, "share_id")
        return await self._call(
            "POST",
            f"/v1/shares/{sid}/accept",
            resource="share",
        )

    async def decline_share(self, share_id: str) -> dict:
        """Decline a pending share invitation."""
        sid = require(share_id, "share_id")
        return await self._call(
            "POST",
            f"/v1/shares/{sid}/decline",
            resource="share",
        )

    async def create_share_link(
        self,
        share_id: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> dict:
        """Generate or refresh a deep-link for a share."""
        sid = require(share_id, "share_id")
        return await self._call(
            "POST",
            f"/v1/shares/{sid}/link",
            json=payload,
            resource="share",
        )

    async def open_share(self, share_id: str) -> dict:
        """Resolve a share's target resource and effective access block."""
        sid = require(share_id, "share_id")
        return await self._call(
            "GET",
            f"/v1/shares/{sid}/open",
            resource="share",
        )

    async def resend_share(self, share_id: str) -> dict:
        """Resend notification for a pending share invite."""
        sid = require(share_id, "share_id")
        return await self._call(
            "POST",
            f"/v1/shares/{sid}/resend",
            resource="share",
        )

    # -- live presence --------------------------------------------------

    async def heartbeat(
        self,
        *,
        resource_type: str,
        resource_id: str,
        owner_id: str | None = None,
        status: str | None = None,
        surface: str | None = None,
        device_id: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        """Publish lightweight coworking presence heartbeat (``PresenceHeartbeatIn``)."""
        body: dict[str, Any] = {
            "resource_type": require(resource_type, "resource_type"),
            "resource_id": require(resource_id, "resource_id"),
        }
        if owner_id:
            body["owner_id"] = owner_id
        if status:
            body["status"] = status
        if surface:
            body["surface"] = surface
        if device_id:
            body["device_id"] = device_id
        if session_id:
            body["session_id"] = session_id
        return await self._call(
            "POST",
            "/v1/presence/heartbeat",
            json=body,
            resource="presence",
        )

    async def presence(self, resource_type: str, resource_id: str) -> dict:
        """Fetch live participants currently viewing or steering a shared resource."""
        rtype = require(resource_type, "resource_type")
        rid = require(resource_id, "resource_id")
        return await self._call(
            "GET",
            f"/v1/presence/{rtype}/{rid}",
            resource="presence",
        )
