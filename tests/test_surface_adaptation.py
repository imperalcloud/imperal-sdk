# -*- coding: utf-8 -*-
# Copyright (c) 2026 Imperal, Inc.
# Licensed under the AGPL-3.0 License.
"""Tests for ctx.surface dynamic situational awareness."""
import pytest
from imperal_sdk.context import Context, UserContext


def test_ctx_surface_defaults_to_panel():
    user = UserContext(imperal_id="imp_u_123", email="user@imperal.io", tenant_id="default", role="user")
    ctx = Context(user=user)
    assert ctx.surface == "panel"


def test_ctx_surface_from_metadata():
    user = UserContext(imperal_id="imp_u_123", email="user@imperal.io", tenant_id="default", role="user")
    ctx = Context(user=user, _metadata={"surface": "terminal"})
    assert ctx.surface == "terminal"

    ctx_tg = Context(user=user, _metadata={"caller_surface": "telegram"})
    assert ctx_tg.surface == "telegram"
