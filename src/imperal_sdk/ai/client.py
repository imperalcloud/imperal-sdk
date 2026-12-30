# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
from __future__ import annotations
from dataclasses import dataclass, field

from imperal_sdk._gateway import GatewayClient
from imperal_sdk._shared_http import shared_http


@dataclass
class CompletionResult:
    text: str
    model: str = ""
    usage: dict = field(default_factory=dict)
    stop_reason: str = ""
    # Backward compat: tokens_used mirrors usage total_tokens when available
    tokens_used: int = 0


class AIClient(GatewayClient):
    """AI completion client. Usage auto-metered by platform."""

    def __init__(
        self,
        gateway_url: str,
        auth_token: str = "",
        extension_id: str = "",
        service_token: str = "",
        acting_user: str = "",
    ):
        super().__init__(
            gateway_url=gateway_url,
            service_token=service_token,
            user_id=acting_user,
            extension_id=extension_id,
            auth_token=auth_token,
        )

    @property
    def _acting_user(self) -> str:
        return self._user_id

    @_acting_user.setter
    def _acting_user(self, value: str) -> None:
        self._user_id = value or ""

    async def complete(self, prompt: str, model: str = "claude-sonnet-4-6", **kwargs) -> CompletionResult:
        resp = await self._request_raw(
            "POST",
            "/v1/internal/ai/complete",
            json={
                "prompt": prompt,
                "model": model,
                "extension_id": self._extension_id,
                **kwargs,
            },
            timeout=120,
            idempotent=False,
            http_factory=shared_http,
        )
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage", {})
        tokens_used = data.get("tokens_used", usage.get("total_tokens", 0))
        return CompletionResult(
            text=data.get("text", ""),
            model=data.get("model", model),
            usage=usage,
            stop_reason=data.get("stop_reason", ""),
            tokens_used=tokens_used,
        )
