# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Realtime Sync & Zero-Trust Stream namespace (``ctx.realtime``)."""
from imperal_sdk.realtime.client import (
    REALTIME_SCOPES,
    RealtimeClient,
    normalize_event_scopes,
)

__all__ = [
    "REALTIME_SCOPES",
    "RealtimeClient",
    "normalize_event_scopes",
]
