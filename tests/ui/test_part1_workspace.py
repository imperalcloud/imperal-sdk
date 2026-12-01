"""Tests for Part 1 Contract v2.1 UI constructors in imperal_sdk.ui."""
from __future__ import annotations

import inspect
import pytest

from imperal_sdk import ui


def test_workspace_shell_and_children_serialization():
    shell = ui.WorkspaceShell(
        active_view="talk",
        views=[
            {"id": "talk", "label": "Разговор"},
            {"id": "canvas", "label": "Холст", "badge": 2},
            {"id": "timeline", "label": "Лента"},
            {"id": "files", "label": "Файлы", "disabled": True},
        ],
        header=ui.Header(
            text="UI Kit Next",
            level=1,
            icon="Layers",
            status_summary={"work": 2, "wait": 1, "idle": 3, "fail": 0},
            badges=[{"label": "Часть 1", "tone": "info"}],
            actions=[ui.Button("Автораскладка", on_click=ui.Call("canvas.layout.auto"))],
        ),
        center=ui.Stack(
            [
                ui.MessageFeed(
                    messages=[
                        {
                            "id": "m1",
                            "seq": 10,
                            "role": "user",
                            "kind": "request",
                            "surface": "panel",
                            "content": "Проверь контракт",
                            "ts": "2026-12-01T01:00:00Z",
                        }
                    ],
                    conversation_id="conv-1",
                    has_more=True,
                    next_before_seq=9,
                    on_load_more=ui.Call("message.load_more"),
                ),
                ui.MessageComposer(
                    on_send=ui.Call("message.send"),
                    placeholder="Написать…",
                    allow_attachments=True,
                ),
            ]
        ),
        right_dock=ui.SlideOver(
            title="Детали",
            mode="docked",
            children=[
                ui.Tabs(
                    tabs=[
                        {"id": "summary", "label": "Сводка", "badge": 1, "dot_tone": "info"},
                        {"id": "gates", "label": "Ворота"},
                    ],
                    active_tab="summary",
                    overflow="collapse",
                    trailing_action=ui.Button("Новая доска", size="sm"),
                    on_change=ui.Call("tabs.change"),
                )
            ],
            on_close=ui.Call("slideover.close"),
        ),
        right_dock_open=True,
        command_bar={"placeholder": "Найти…", "items": []},
        on_view_change=ui.Call("workspace.view.change"),
        on_toggle_right_dock=ui.Call("workspace.dock.toggle"),
    )

    d = shell.to_dict()
    assert d["type"] == "WorkspaceShell"
    assert d["props"]["active_view"] == "talk"
    assert d["props"]["header"]["type"] == "Header"
    assert d["props"]["header"]["props"]["status_summary"] == {
        "work": 2,
        "wait": 1,
        "idle": 3,
        "fail": 0,
    }
    assert d["props"]["right_dock"]["props"]["mode"] == "docked"
    tabs_node = d["props"]["right_dock"]["props"]["children"][0]
    assert tabs_node["props"]["active_tab"] == "summary"
    assert tabs_node["props"]["overflow"] == "collapse"

    with pytest.raises(ValueError):
        ui.WorkspaceShell(
            active_view="unknown",
            views=[],
            header=ui.Header("x"),
            center=ui.Text("y"),
        )


def test_gate_card_and_diff_view():
    gate = ui.GateCard(
        confirmation_id="conf-42",
        action="billing.charge",
        user_id="imp_u_1",
        requires_panel_release=True,
        human_only=True,
        app_id="billing",
        params={"amount": 10},
        ttl=300,
        on_decide=ui.Call("gate.decide"),
    ).to_dict()

    assert gate["type"] == "GateCard"
    assert gate["props"]["confirmation_id"] == "conf-42"
    assert gate["props"]["requires_panel_release"] is True
    assert gate["props"]["human_only"] is True

    diff = ui.DiffView(
        path="src/index.ts",
        language="ts",
        additions=3,
        deletions=1,
        truncated=True,
        hunks=[
            {
                "header": "@@ -1,2 +1,4 @@",
                "lines": [{"kind": "add", "new_line": 2, "text": "export * from './catalog';"}],
            }
        ],
    ).to_dict()

    assert diff["type"] == "DiffView"
    assert diff["props"]["path"] == "src/index.ts"
    assert diff["props"]["truncated"] is True


def test_canvas_v2_timeline_ops_agent_presence_and_morphing_state():
    canvas = ui.Canvas(
        nodes=[
            {
                "id": "sess-1",
                "kind": "session",
                "surface": "terminal",
                "name": "Webbee",
                "title": "UI Kit Next",
                "state": "work",
                "task": "Step 2.6",
                "done": 5,
                "all": 7,
                "need": "",
                "needs": 0,
                "error": "",
                "project": "kit",
                "moved_at": 1764550000,
            }
        ],
        links=[
            {
                "id": "l-1",
                "from": "sess-1",
                "to": "sess-2",
                "about": "contract",
                "expects": "check",
                "at": 1764550010,
            }
        ],
        building=False,
        version=5,
        counts={"work": 1, "wait": 0, "idle": 0, "fail": 0},
        first=[],
        board={"id": "main-board", "name": "Main", "goal": "", "color": "blue", "agents": {}, "pairs": []},
        board_version=3,
        board_names={"sess-1": "Ведущий"},
        selected_node_id="sess-1",
        on_node_click=ui.Call("canvas.node.select"),
        on_node_move=ui.Call("canvas.node.move"),
        on_pair_upsert=ui.Call("canvas.pair.upsert"),
        on_pair_delete=ui.Call("canvas.pair.delete"),
        on_auto_layout=ui.Call("canvas.layout.auto"),
    ).to_dict()

    assert canvas["type"] == "Canvas"
    assert len(canvas["props"]["links"]) == 1
    assert canvas["props"]["board_version"] == 3
    assert canvas["props"]["board_names"] == {"sess-1": "Ведущий"}

    tl = ui.Timeline(
        turns=[{"ref": "t-1", "steps": [{"step_id": "s1", "app_id": "k", "tool": "read", "intent": "read", "ok": True, "duration_ms": 10, "price": 0, "ts_ms": 1000}]}],
        active_tasks=[{"task_id": "tk-1", "app_id": "k", "message_preview": "Run", "status": "running", "progress": 50, "progress_message": "half", "created_at": 1, "completed_at": None, "duration_ms": None, "visible": True}],
        processes=[{"name": "watcher", "status": "running", "last_run": None, "interval": "60s"}],
        on_cancel_task=ui.Call("task.cancel"),
    ).to_dict()
    assert tl["type"] == "Timeline"
    assert len(tl["props"]["turns"]) == 1
    assert len(tl["props"]["active_tasks"]) == 1
    assert len(tl["props"]["processes"]) == 1

    ap = ui.AgentPresence(status="wait", action="Check", need="Подтверди релиз", needs=2).to_dict()
    assert ap["props"]["status"] == "wait"
    assert ap["props"]["need"] == "Подтверди релиз"
    assert ap["props"]["needs"] == 2

    ms = ui.MorphingState(context="ctx", summary="Sum", confirm_label="Подтвердить").to_dict()
    assert ms["props"]["confirm_label"] == "Подтвердить"

    # Contract v2.1 §1.4.2: Button author constructor MUST NOT expose requires_panel_release
    btn_params = inspect.signature(ui.Button).parameters
    assert "requires_panel_release" not in btn_params
