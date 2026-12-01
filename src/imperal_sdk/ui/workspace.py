"""Imperal SDK · Workspace & Room UI Components (Part 1 Contract v2.1).

Constructors for the unified WorkspaceShell and its Part 1 nodes built on live
kernel and gateway endpoints:
- WorkspaceShell (four views: talk / canvas / timeline / files)
- MessageFeed (live /v1/conversations/{id}/messages + kind/role rules)
- MessageComposer (message.send with optional attachments)
- GateCard (live /v1/confirmations/* + requires_panel_release / human_only)
- DiffView (presentational hunk diff with truncated flag)
"""
from __future__ import annotations

from typing import Any, Literal
from .base import UIAction, UINode

WorkspaceViewId = Literal["talk", "canvas", "timeline", "files"]
WORKSPACE_VIEW_IDS: tuple[str, ...] = ("talk", "canvas", "timeline", "files")


def WorkspaceShell(
    active_view: WorkspaceViewId | str,
    views: list[dict[str, Any]],
    header: UINode,
    center: UINode,
    *,
    left_rail: UINode | None = None,
    right_dock: UINode | None = None,
    right_dock_open: bool = True,
    command_bar: dict[str, Any] | None = None,
    on_view_change: UIAction | None = None,
    on_toggle_right_dock: UIAction | None = None,
) -> UINode:
    """Unified workspace shell with view switcher, header, optional left rail and right dock."""
    if active_view not in WORKSPACE_VIEW_IDS:
        raise ValueError(
            f"ui.WorkspaceShell: active_view must be one of {WORKSPACE_VIEW_IDS}, "
            f"got {active_view!r}"
        )
    props: dict[str, Any] = {
        "active_view": active_view,
        "views": views,
        "header": header,
        "center": center,
        "right_dock_open": right_dock_open,
    }
    if left_rail is not None:
        props["left_rail"] = left_rail
    if right_dock is not None:
        props["right_dock"] = right_dock
    if command_bar is not None:
        props["command_bar"] = command_bar
    if on_view_change is not None:
        props["on_view_change"] = on_view_change
    if on_toggle_right_dock is not None:
        props["on_toggle_right_dock"] = on_toggle_right_dock
    return UINode(type="WorkspaceShell", props=props)


def MessageFeed(
    messages: list[dict[str, Any]],
    *,
    conversation_id: str | None = None,
    has_more: bool = False,
    next_before_seq: int | None = None,
    loading_more: bool = False,
    on_load_more: UIAction | None = None,
) -> UINode:
    """Conversation message feed backed by GET /v1/conversations/{id}/messages."""
    props: dict[str, Any] = {
        "messages": messages,
    }
    if conversation_id is not None:
        props["conversation_id"] = conversation_id
    if has_more:
        props["has_more"] = True
    if next_before_seq is not None:
        props["next_before_seq"] = next_before_seq
    if loading_more:
        props["loading_more"] = True
    if on_load_more is not None:
        props["on_load_more"] = on_load_more
    return UINode(type="MessageFeed", props=props)


def MessageComposer(
    on_send: UIAction,
    *,
    placeholder: str | None = None,
    disabled: bool = False,
    sending: bool = False,
    allow_attachments: bool = False,
) -> UINode:
    """Multiline conversation message composer dispatching message.send."""
    props: dict[str, Any] = {
        "on_send": on_send,
    }
    if placeholder is not None:
        props["placeholder"] = placeholder
    if disabled:
        props["disabled"] = True
    if sending:
        props["sending"] = True
    if allow_attachments:
        props["allow_attachments"] = True
    return UINode(type="MessageComposer", props=props)


def GateCard(
    confirmation_id: str,
    action: str,
    user_id: str,
    requires_panel_release: bool,
    *,
    human_only: bool | None = None,
    app_id: str | None = None,
    params: dict[str, Any] | None = None,
    status: str | None = None,
    created_at: float | int | str | None = None,
    ttl: float | int | None = None,
    released_via: str | None = None,
    released_at: float | int | str | None = None,
    on_decide: UIAction | None = None,
) -> UINode:
    """Confirmation gate card backed by /v1/confirmations/*."""
    props: dict[str, Any] = {
        "confirmation_id": confirmation_id,
        "action": action,
        "user_id": user_id,
        "requires_panel_release": bool(requires_panel_release),
    }
    if human_only is not None:
        props["human_only"] = bool(human_only)
    if app_id is not None:
        props["app_id"] = app_id
    if params is not None:
        props["params"] = params
    if status is not None:
        props["status"] = status
    if created_at is not None:
        props["created_at"] = created_at
    if ttl is not None:
        props["ttl"] = ttl
    if released_via is not None:
        props["released_via"] = released_via
    if released_at is not None:
        props["released_at"] = released_at
    if on_decide is not None:
        props["on_decide"] = on_decide
    return UINode(type="GateCard", props=props)


def DiffView(
    path: str,
    hunks: list[dict[str, Any]],
    *,
    language: str | None = None,
    additions: int | None = None,
    deletions: int | None = None,
    truncated: bool = False,
) -> UINode:
    """Presentational unified diff view with optional truncation banner."""
    props: dict[str, Any] = {
        "path": path,
        "hunks": hunks,
    }
    if language is not None:
        props["language"] = language
    if additions is not None:
        props["additions"] = additions
    if deletions is not None:
        props["deletions"] = deletions
    if truncated:
        props["truncated"] = True
    return UINode(type="DiffView", props=props)
