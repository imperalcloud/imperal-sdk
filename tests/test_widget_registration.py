"""Tests for @ext.widget() metadata registration parity with _panels/_tray/_menu_items."""
from __future__ import annotations

import pytest

from imperal_sdk import Extension, ui
from imperal_sdk.testing import MockContext


@pytest.mark.asyncio
async def test_widget_decorator_registers_metadata_and_synthetic_tool():
    ext = Extension("widget-demo", version="1.0.0")

    @ext.widget(
        "kpi_card",
        slot="dashboard.stats",
        label="Active Users",
        icon="Users",
        refresh="signal",
        order=10,
    )
    async def render_kpi(ctx):
        return ui.Stat(label="Active Users", value=42, color="green")

    # Parity with _panels / _tray / _menu_items: stored in self._widgets & ext.widgets
    assert "kpi_card" in ext._widgets
    assert ext.widgets is ext._widgets
    meta = ext.widgets["kpi_card"]
    assert meta["widget_id"] == "kpi_card"
    assert meta["slot"] == "dashboard.stats"
    assert meta["label"] == "Active Users"
    assert meta["icon"] == "Users"
    assert meta["refresh"] == "signal"
    assert meta["order"] == 10

    # Synthetic tool registered and serializes UINode cleanly
    tool_name = "__widget__kpi_card"
    assert tool_name in ext.tools
    assert ext.tools[tool_name].description == "Widget: Active Users"

    ctx = MockContext(user_id="imp_u_alice")
    res = await ext.call_tool(tool_name, ctx)
    assert res["widget_id"] == "kpi_card"
    assert res["ui"]["type"] == "Stat"
    assert res["ui"]["props"]["value"] == 42


@pytest.mark.asyncio
async def test_widget_decorator_defaults_and_dict_passthrough():
    ext = Extension("widget-defaults", version="1.0.0")

    @ext.widget("mini_status")
    async def render_status(ctx):
        return {"ok": True, "count": 3}

    meta = ext.widgets["mini_status"]
    assert meta == {
        "widget_id": "mini_status",
        "slot": "dashboard.stats",
        "label": "mini_status",
        "icon": "",
    }

    ctx = MockContext(user_id="imp_u_bob")
    res = await ext.call_tool("__widget__mini_status", ctx)
    assert res == {"ok": True, "count": 3}
