# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Tests for Zero-Worker Declarative Views, Commands, BudgetLines, V36, and migrate-views CLI."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from imperal_sdk import (
    BudgetLines,
    CommandResult,
    Extension,
    ViewSpec,
    generate_manifest,
    project_view_to_text,
    validate_extension,
)
from imperal_sdk.cli.main import cli
from imperal_sdk.manifest_schema import validate_manifest_dict


def test_zero_worker_view_and_command_manifest_roundtrip():
    ext = Extension(
        "zero-notes",
        version="1.0.0",
        display_name="Zero Notes",
        description="Zero-worker notes extension rendered natively from Store and Commands.",
    )

    @ext.command(
        "archive_note",
        description="Archive a note and refresh the notes view.",
        action_type="write",
        refresh_views=["notes-list"],
        emit_signals=["notes.changed"],
    )
    async def archive_note(ctx, note_id: str = ""):
        return CommandResult(
            ok=True,
            message=f"Archived {note_id}",
            refresh_views=["notes-list"],
            emit_signals={"notes.changed": True},
        )

    spec = ext.view(
        "notes-list",
        title="Notes",
        layout="table",
        slot="center",
        source={"kind": "store", "collection": "notes"},
        columns=[
            {"key": "title", "label": "Title", "kind": "text"},
            {"key": "status", "label": "Status", "kind": "badge"},
        ],
        actions=[
            {
                "id": "archive",
                "label": "Archive",
                "command": "archive_note",
                "scope": "row",
                "shortcut": "a",
            }
        ],
        refresh="on_command",
    )

    assert isinstance(spec, ViewSpec)
    # Zero-worker view registers NO synthetic __panel__* tool
    assert not any(name.startswith("__panel__") for name in ext.tools)
    assert "archive_note" in ext.commands
    assert "__cmd__archive_note" in ext.tools

    # Declarative zero-worker tray & menu_item register NO synthetic worker tools
    ext.tray(
        "notes-count",
        icon="FileText",
        zone="status",
        declarative=True,
        source={"kind": "signal", "signal_key": "notes.count"},
        view_id="notes-list",
    )
    ext.menu_item(
        "open-notes",
        label="Open Notes",
        icon="FileText",
        declarative=True,
        view_id="notes-list",
    )
    assert "__tray__notes-count" not in ext.tools
    assert "__menu__open-notes" not in ext.tools

    manifest = generate_manifest(ext)
    assert len(manifest["views"]) == 1
    assert manifest["views"][0]["view_id"] == "notes-list"
    assert len(manifest["commands"]) == 1
    assert manifest["commands"][0]["name"] == "archive_note"
    assert manifest["tray"][0]["declarative"] is True
    assert manifest["menu"][0]["declarative"] is True

    issues = validate_manifest_dict(manifest)
    assert issues == []


async def test_call_command_normalizes_sync_and_async_results():
    ext = Extension("cmd-app", display_name="Cmd App", description="Command runner test app.")

    @ext.command("sync_ping", description="Synchronous command returning plain dict.")
    def sync_ping(ctx, label: str = "ok"):
        return {"ok": True, "message": f"sync:{label}"}

    @ext.command("async_ping", description="Async command returning CommandResult.")
    async def async_ping(ctx, label: str = "ok"):
        return CommandResult(ok=True, message=f"async:{label}", refresh_views=["main"])

    r1 = await ext.call_command("sync_ping", None, label="a")
    r2 = await ext.call_command("async_ping", None, label="b")
    assert isinstance(r1, CommandResult) and r1.message == "sync:a"
    assert isinstance(r2, CommandResult) and r2.refresh_views == ["main"]


def test_command_result_rejects_unsafe_navigate_url():
    ok_res = CommandResult(ok=True, navigate_to="/ext/notes")
    assert ok_res.navigate_to == "/ext/notes"

    with pytest.raises(ValueError, match="forbidden URL scheme"):
        CommandResult(ok=True, navigate_to="javascript:alert(1)")


def test_budget_lines_and_project_view_to_text():
    buf = BudgetLines(max_lines=3, max_width=24)
    buf.add("Line 1 is much longer than twenty four chars")
    buf.add("Line 2")
    buf.add("Line 3")
    buf.add("Line 4 dropped")
    rendered = buf.render()
    lines = rendered.splitlines()
    assert len(lines) <= 3
    assert all(len(line) <= 24 for line in lines)
    assert "more line" in lines[-1]

    view = ViewSpec(
        view_id="servers",
        title="Servers",
        layout="table",
        columns=[
            {"key": "host", "label": "Host"},
            {"key": "state", "label": "State"},
        ],
        actions=[{"id": "reload", "label": "Reload", "command": "reload_all", "shortcut": "r"}],
    )
    text = project_view_to_text(
        view,
        data=[{"host": "gw-1", "state": "ok"}, {"host": "db-1", "state": "warn"}],
        max_lines=10,
        max_width=80,
    )
    assert "Servers" in text
    assert "gw-1 | ok" in text
    assert "Reload [r] -> reload_all" in text


def test_v36_validator_catches_broken_view_command_and_declarative_refs():
    ext = Extension(
        "broken-views",
        display_name="Broken Views",
        description="Extension with dangling zero-worker view and command references.",
    )
    ext.view(
        "dash",
        title="Dash",
        layout="list",
        source={"kind": "command", "command": "missing_source_cmd"},
        actions=[{"id": "go", "label": "Go", "command": "missing_action_cmd"}],
    )
    ext.tray(
        "bad-tray",
        icon="Bell",
        declarative=True,
        view_id="nonexistent-view",
        command="missing_tray_cmd",
    )
    ext.menu_item(
        "bad-menu",
        label="Bad Menu",
        declarative=True,
        view_id="nonexistent-view",
    )

    report = validate_extension(ext)
    v36_msgs = [i.message for i in report.issues if i.rule == "V36"]
    assert any("missing_source_cmd" in m for m in v36_msgs)
    assert any("missing_action_cmd" in m for m in v36_msgs)
    assert any("nonexistent-view" in m for m in v36_msgs)
    assert any("missing_tray_cmd" in m for m in v36_msgs)


def test_cli_migrate_views_outputs_json_skeletons(tmp_path: Path):
    (tmp_path / "main.py").write_text(
        "from imperal_sdk import Extension\n"
        "ext = Extension('legacy-app', display_name='Legacy', description='Legacy worker UI app for migration test.')\n"
        "@ext.panel('overview', slot='center', title='Overview')\n"
        "async def overview(ctx):\n"
        "    return None\n"
        "@ext.tray('alerts', icon='Bell')\n"
        "async def alerts(ctx):\n"
        "    return None\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    result = runner.invoke(cli, ["migrate-views", str(tmp_path), "--as-json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["app_id"] == "legacy-app"
    data = payload["migrations"]
    kinds = {item["kind"] for item in data}
    assert "view" in kinds
    assert "tray" in kinds
    view_item = next(item for item in data if item["kind"] == "view")
    assert view_item["view_spec"]["view_id"] == "overview"


def test_view_spec_and_block_priority_and_skeleton_hint_contract():
    from imperal_sdk import ViewBlock, ViewSkeletonHint, ViewSpec, ui
    from imperal_sdk.views.spec import get_view_spec_schema

    hint = ViewSkeletonHint(variant="table", rows=6, columns=4, height="320px")
    assert hint.variant == "table"
    assert hint.rows == 6
    assert hint.columns == 4
    assert hint.height == "320px"

    # Safe CSS length edge cases
    for valid_len in ("auto", "0", "16px", "12.5rem", "2.25em", "50%", "40dvh", "80vh", "24ch"):
        assert ViewSkeletonHint(height=valid_len).height == valid_len

    # Unsafe / invalid CSS length values must fail closed
    for bad_len in (
        "-10px",
        "calc(100% - 20px)",
        "url(javascript:alert(1))",
        "var(--evil)",
        "100px; background:red",
        "expression(alert(1))",
        "100px\ncolor:red",
        "99999px",
        "100vw",
        "<script>",
        "100",
    ):
        with pytest.raises(ValueError):
            ViewSkeletonHint(height=bad_len)

    # Bounds and extra="forbid"
    with pytest.raises(ValueError):
        ViewSkeletonHint(rows=0)
    with pytest.raises(ValueError):
        ViewSkeletonHint(rows=21)
    with pytest.raises(ValueError):
        ViewSkeletonHint(columns=0)
    with pytest.raises(ValueError):
        ViewSkeletonHint(columns=9)
    with pytest.raises(ValueError):
        ViewSkeletonHint(variant="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ViewSkeletonHint.model_validate({"variant": "card", "extra_field": 1})

    ext = Extension(
        "instant-notes",
        version="1.0.0",
        display_name="Instant Notes",
        description="Tests priority and ViewSkeletonHint on ViewSpec and ViewBlock.",
    )
    spec = ext.view(
        "notes-dashboard",
        title="Notes Dashboard",
        layout="dashboard",
        slot="center",
        priority="critical",
        skeleton={"variant": "metrics", "rows": 2, "columns": 4, "height": "140px"},
        blocks=[
            ViewBlock(
                id="summary-metrics",
                kind="metrics",
                priority="critical",
                skeleton=ViewSkeletonHint(variant="metrics", rows=1, columns=3, height="96px"),
            ),
            ViewBlock(
                id="recent-table",
                kind="table",
                priority="normal",
                skeleton=ViewSkeletonHint(variant="table", rows=8, columns=4, height="24rem"),
            ),
            ViewBlock(
                id="activity-feed",
                kind="timeline",
                priority="deferred",
                skeleton=ViewSkeletonHint(variant="timeline", rows=5, height="auto"),
            ),
        ],
    )
    assert isinstance(spec, ViewSpec)
    assert spec.priority == "critical"
    assert spec.skeleton is not None and spec.skeleton.variant == "metrics"
    assert [b.priority for b in spec.blocks] == ["critical", "normal", "deferred"]

    manifest = generate_manifest(ext)
    issues = validate_manifest_dict(manifest)
    assert issues == []
    view_json = manifest["views"][0]
    assert view_json["priority"] == "critical"
    assert view_json["skeleton"] == {
        "variant": "metrics",
        "rows": 2,
        "columns": 4,
        "height": "140px",
    }
    assert view_json["blocks"][2]["priority"] == "deferred"
    assert view_json["blocks"][2]["skeleton"] == {"variant": "timeline", "rows": 5, "height": "auto"}

    # JSON Schema keeps additionalProperties: false everywhere
    schema = get_view_spec_schema()
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["ViewBlock"]["additionalProperties"] is False
    assert schema["$defs"]["ViewSkeletonHint"]["additionalProperties"] is False
    assert "priority" in schema["properties"]
    assert "skeleton" in schema["properties"]
    assert "priority" in schema["$defs"]["ViewBlock"]["properties"]
    assert "skeleton" in schema["$defs"]["ViewBlock"]["properties"]

    # Ensure transitional ui.Deferred is exported under ui.*
    assert hasattr(ui, "Deferred")


def test_ui_deferred_node_validation_and_serialization():
    from imperal_sdk import ViewSkeletonHint, ui
    from imperal_sdk.manifest_schema_ui import Panel, UINode as ManifestUINode

    # 1. Valid with string preset
    node_str = ui.Deferred(
        "recent-activity",
        load=ui.Call("load_recent_activity", limit=10),
        skeleton="timeline",
        priority="deferred",
        title="Recent Activity",
    )
    wire = node_str.to_dict()
    assert wire == {
        "type": "Deferred",
        "props": {
            "id": "recent-activity",
            "load": {"action": "call", "function": "load_recent_activity", "params": {"limit": 10}},
            "skeleton": {"variant": "timeline"},
            "priority": "deferred",
            "title": "Recent Activity",
        },
    }
    # Valid inside manifest_schema_ui.UINode and Panel.tree
    ManifestUINode.model_validate(wire)
    Panel.model_validate({"slot": "right", "tree": wire})

    # 2. Valid with ViewSkeletonHint and dict and default None
    node_hint = ui.Deferred(
        "metrics_box",
        load=ui.Call("get_metrics"),
        skeleton=ViewSkeletonHint(variant="metrics", rows=2, columns=3, height="180px"),
        priority="critical",
    )
    assert node_hint.to_dict()["props"]["skeleton"] == {
        "variant": "metrics",
        "rows": 2,
        "columns": 3,
        "height": "180px",
    }
    node_dict = ui.Deferred(
        "table_box",
        load=ui.Call("get_rows"),
        skeleton={"variant": "table", "rows": 5, "columns": 4, "height": "20rem"},
        priority="normal",
    )
    assert node_dict.to_dict()["props"]["skeleton"]["variant"] == "table"
    node_default = ui.Deferred("auto-box", load=ui.Call("get_auto"))
    assert node_default.to_dict()["props"]["skeleton"] == {"variant": "auto"}
    assert node_default.to_dict()["props"]["priority"] == "deferred"

    # 3. Fail-closed validation checks
    for bad_id in ("", "1bad", "BadId", "bad id", "bad<script>", "a" * 65):
        with pytest.raises(ValueError, match="ui.Deferred id"):
            ui.Deferred(bad_id, load=ui.Call("ok_fn"))

    with pytest.raises(ValueError, match="UIAction"):
        ui.Deferred("ok-id", load={"action": "call", "function": "ok_fn"})  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="must be 'call'"):
        ui.Deferred("ok-id", load=ui.Open("https://imperal.io"))

    with pytest.raises(ValueError, match="must be 'call'"):
        ui.Deferred("ok-id", load=ui.Navigate("/ext/notes"))

    with pytest.raises(ValueError, match="load function"):
        ui.Deferred("ok-id", load=ui.Call("bad fn()"))

    with pytest.raises(ValueError, match="priority"):
        ui.Deferred("ok-id", load=ui.Call("ok_fn"), priority="urgent")  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        ui.Deferred("ok-id", load=ui.Call("ok_fn"), skeleton="unknown_preset")

    with pytest.raises(ValueError):
        ui.Deferred("ok-id", load=ui.Call("ok_fn"), skeleton={"variant": "card", "height": "calc(100%)"})

    with pytest.raises(ValueError):
        ui.Deferred("ok-id", load=ui.Call("ok_fn"), skeleton={"variant": "card", "html": "<img onerror=1>"})

    with pytest.raises(ValueError, match="plain text"):
        ui.Deferred("ok-id", load=ui.Call("ok_fn"), title="<b>Injected</b>")

    # Manifest UINode validator also rejects forged Deferred payloads
    with pytest.raises(ValueError):
        ManifestUINode.model_validate(
            {
                "type": "Deferred",
                "props": {
                    "id": "ok-id",
                    "load": {"action": "open", "url": "https://evil.example"},
                },
            }
        )
