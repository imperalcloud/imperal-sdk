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
