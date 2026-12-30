# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Skeleton HTTP client.

v1.6.0 breaking changes:

- ``SkeletonClient.update()`` removed. The kernel ``skeleton_save_section``
  platform operation is the sole writer. Extensions return fresh data from
  their ``@ext.skeleton`` tool and the kernel persists it.
- URL path rewritten to ``/v1/internal/skeleton/{app_id}/{user_id}/{section}``
  (app_id FIRST, matches Auth GW v1.6.0 router + kernel canonical platform
  state store key for this section). Query-string ``extension_id``
  parameter removed.
- Constructor accepts a ``call_token`` (HMAC call-token from
  :mod:`imperal_sdk.security.call_token`). Sent as ``Authorization:
  ImperalCallToken <token>`` alongside the historical ``X-Service-Token``.
"""
from __future__ import annotations
from typing import Any

from imperal_sdk._gateway import GatewayClient


class SkeletonClient(GatewayClient):
    """Read-only HTTP client for kernel-persisted skeleton sections."""

    def __init__(
        self,
        gateway_url: str,
        auth_token: str = "",
        extension_id: str = "",
        user_id: str = "",
        service_token: str = "",
        call_token: str = "",
        tenant_id: str = "default",
    ):
        eff_token = auth_token or service_token
        super().__init__(
            gateway_url=gateway_url,
            service_token=eff_token,
            user_id=user_id,
            extension_id=extension_id,
            tenant_id=tenant_id,
            auth_token=eff_token,
            call_token=call_token,
        )

    @property
    def _token(self) -> str:
        """Backward-compatible alias used by Context._rebuild_skeleton_for."""
        return self._service_token

    async def get(self, section: str) -> Any:
        resp = await self._request_raw(
            "GET",
            f"/v1/internal/skeleton/{self._extension_id}/{self._user_id}/{section}",
            timeout=10,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json().get("data")
