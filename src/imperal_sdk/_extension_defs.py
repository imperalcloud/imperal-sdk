# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Internal manifest definition dataclasses for :class:`imperal_sdk.extension.Extension`.

Re-exported from :mod:`imperal_sdk.extension` for full backward compatibility.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from imperal_sdk.types.contributions import (
    DEFAULT_TRAY_BADGE_STYLE,
    DEFAULT_TRAY_ICON_COLOR,
)


@dataclass
class ToolDef:
    name: str
    func: Callable
    scopes: list[str] = field(default_factory=list)
    description: str = ""
    # Cross-Extension Unix Piping (Point 3)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)


@dataclass
class SignalDef:
    name: str
    func: Callable
    # Cross-Extension Unix Piping (Point 3)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)


@dataclass
class ScheduleDef:
    name: str
    func: Callable
    cron: str


@dataclass
class LifecycleHook:
    name: str
    func: Callable
    version: str = ""  # only for on_upgrade


@dataclass
class HealthCheckDef:
    func: Callable


@dataclass
class WebhookDef:
    path: str
    func: Callable
    method: str = "POST"
    secret_header: str = ""

    def to_manifest(self) -> dict:
        return {
            "path": self.path,
            "method": self.method,
            "secret_header": self.secret_header,
        }


@dataclass
class OAuthDef:
    """One @ext.oauth provider declaration for the unified OAuth-connect flow."""

    provider: str
    collection: str | None = None
    scopes: list | None = None
    has_hook: bool = False

    def to_manifest(self) -> dict:
        return {
            "provider": self.provider,
            "collection": self.collection,
            "scopes": list(self.scopes or []),
            "has_hook": self.has_hook,
        }


@dataclass
class EventHandlerDef:
    event_type: str
    func: Callable

    def to_manifest(self) -> dict:
        return {"type": self.event_type, "handler": self.func.__name__}


@dataclass
class EmitsDef:
    event_type: str
    schema_ref: str | None = None

    def to_manifest(self) -> dict:
        out: dict = {"type": self.event_type}
        if self.schema_ref is not None:
            out["schema_ref"] = self.schema_ref
        return out


@dataclass
class ExposedMethod:
    name: str
    func: Callable
    action_type: str = "read"

    def to_manifest(self) -> dict:
        return {"name": self.name, "action_type": self.action_type}


@dataclass
class TrayDef:
    """System tray item - icon + badge + optional dropdown panel in the OS top bar.

    ``zone`` is what makes the tray a structure instead of a row: see
    ``ALLOWED_TRAY_ZONES``. ``order`` sorts within the zone (ascending); leave
    it at the default to land after the platform's own items, which reserve
    0-99.

    Zero-worker declarative mode (v6.20.0): pass ``declarative=True`` with
    ``source`` / ``badge_expr`` / ``view_id`` / ``command`` so the host renders
    the tray directly from Gateway Store/Signals without calling a Python worker.
    """

    tray_id: str
    func: Optional[Callable] = None
    icon: str = "Circle"
    tooltip: str = ""
    zone: str = "status"
    order: int = 100
    badge_style: str = DEFAULT_TRAY_BADGE_STYLE
    icon_color: str = DEFAULT_TRAY_ICON_COLOR
    source: Optional[dict] = None
    badge_expr: Optional[str] = None
    view_id: Optional[str] = None
    command: Optional[str] = None
    declarative: bool = False

    def to_manifest(self) -> dict:
        out = {
            "tray_id": self.tray_id,
            "icon": self.icon,
            "tooltip": self.tooltip,
            "zone": self.zone,
            "order": self.order,
            "badge_style": self.badge_style,
            "icon_color": self.icon_color,
        }
        if self.source is not None:
            out["source"] = self.source
        if self.badge_expr is not None:
            out["badge_expr"] = self.badge_expr
        if self.view_id is not None:
            out["view_id"] = self.view_id
        if self.command is not None:
            out["command"] = self.command
        if self.declarative:
            out["declarative"] = True
        return out


@dataclass
class MenuItemDef:
    """One entry contributed to the Panel's top-right user menu.

    Two shapes, and the difference is only whether ``path`` is set:

    * ``path`` set - a plain navigation link. The host routes to it directly
      and the handler is never called (it still exists, so the decorator has
      something to decorate and the item can grow a handler later without a
      contract change).
    * no ``path`` - clicking calls ``__menu__{item_id}``, and whatever the
      handler returns is treated exactly like any other panel action result.

    Zero-worker declarative mode (v6.20.0): pass ``declarative=True`` with
    ``path``, ``view_id``, or ``command`` to declare a menu item without
    registering a worker ``__menu__*`` handler.
    """

    item_id: str
    func: Optional[Callable] = None
    label: str = ""
    icon: str = ""
    section: str = "main"
    path: str = ""
    order: int = 100
    danger: bool = False
    view_id: Optional[str] = None
    command: Optional[str] = None
    declarative: bool = False

    def to_manifest(self) -> dict:
        out = {
            "item_id": self.item_id,
            "label": self.label or self.item_id,
            "icon": self.icon,
            "section": self.section,
            "path": self.path,
            "order": self.order,
            "danger": self.danger,
        }
        if self.view_id is not None:
            out["view_id"] = self.view_id
        if self.command is not None:
            out["command"] = self.command
        if self.declarative:
            out["declarative"] = True
        return out


@dataclass
class CommandDef:
    """Zero-worker declarative command registered via ``@ext.command``."""

    name: str
    func: Callable
    title: str = ""
    description: str = ""
    action_type: str = "write"
    scopes: list[str] = field(default_factory=list)
    params_schema: Optional[dict] = None
    refresh_views: list[str] = field(default_factory=list)
    emit_signals: list[str] = field(default_factory=list)
    confirm: Optional[str] = None
    shortcut: Optional[str] = None
    idempotent: bool = False

    def to_manifest(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name,
            "title": self.title or self.name.replace("_", " ").title(),
            "description": self.description,
            "action_type": self.action_type,
            "scopes": list(self.scopes),
            "refresh_views": list(self.refresh_views),
            "emit_signals": list(self.emit_signals),
            "idempotent": bool(self.idempotent),
        }
        if self.params_schema is not None:
            out["params_schema"] = self.params_schema
        if self.confirm is not None:
            out["confirm"] = self.confirm
        if self.shortcut is not None:
            out["shortcut"] = self.shortcut
        return out


__all__ = [
    "ToolDef",
    "SignalDef",
    "ScheduleDef",
    "LifecycleHook",
    "HealthCheckDef",
    "WebhookDef",
    "OAuthDef",
    "EventHandlerDef",
    "EmitsDef",
    "ExposedMethod",
    "TrayDef",
    "MenuItemDef",
    "CommandDef",
]
