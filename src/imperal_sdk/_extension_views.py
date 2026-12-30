# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Internal helpers for zero-worker view/command registration and lifecycle aggregation."""
from __future__ import annotations

import asyncio
from typing import Any, Callable


def build_lifecycle_section(lifecycle: dict, health_check: Any) -> dict:
    """Aggregate _lifecycle hooks + health_check into the manifest lifecycle dict."""
    lc: dict[str, Any] = {}
    for simple_key in ("on_install", "on_uninstall", "on_enable", "on_disable"):
        if simple_key in lifecycle:
            lc[simple_key] = True
    upgrade_versions = sorted(
        hook.version
        for key, hook in lifecycle.items()
        if key.startswith("on_upgrade:")
    )
    if upgrade_versions:
        lc["on_upgrade"] = upgrade_versions
    if health_check is not None:
        lc["health_check"] = {"interval_sec": 60}
    return lc


def build_view_spec(
    view_id: Any,
    *,
    title: str = "",
    layout: str = "list",
    slot: str = "center",
    icon: str = "",
    description: str = "",
    source: Any = None,
    columns: list[Any] | None = None,
    fields: list[Any] | None = None,
    blocks: list[Any] | None = None,
    actions: list[Any] | None = None,
    refresh: str = "manual",
    refresh_signals: list[str] | None = None,
    refresh_interval_sec: int | None = None,
    empty_state: str = "",
    center_overlay: bool = False,
    default_width: int | None = None,
    min_width: int | None = None,
    max_width: int | None = None,
    priority: str = "normal",
    skeleton: Any = None,
):
    """Validate and return a :class:`imperal_sdk.views.spec.ViewSpec`."""
    from imperal_sdk.views.spec import ViewSpec

    if isinstance(view_id, ViewSpec):
        return view_id

    resolved_title = (title or "").strip() or str(view_id).replace("-", " ").replace("_", " ").title()
    payload: dict[str, Any] = {
        "view_id": view_id,
        "title": resolved_title,
        "layout": layout,
        "slot": slot,
        "refresh": refresh,
        "center_overlay": center_overlay,
    }
    optional_truthy = {
        "icon": icon,
        "description": description,
        "empty_state": empty_state,
    }
    for key, val in optional_truthy.items():
        if val:
            payload[key] = val

    optional_not_none = {
        "source": source,
        "columns": columns,
        "fields": fields,
        "blocks": blocks,
        "actions": actions,
        "refresh_signals": refresh_signals,
        "refresh_interval_sec": refresh_interval_sec,
        "default_width": default_width,
        "min_width": min_width,
        "max_width": max_width,
        "skeleton": skeleton,
    }
    for key, val in optional_not_none.items():
        if val is not None:
            payload[key] = val

    if priority != "normal":
        payload["priority"] = priority

    return ViewSpec.model_validate(payload)


def build_command_decl(
    name: str,
    *,
    title: str = "",
    description: str = "",
    action_type: str = "write",
    scopes: list[str] | None = None,
    confirm: bool | str | None = None,
    confirm_message: str | None = None,
    shortcut: str | None = None,
    refresh_views: list[str] | None = None,
    emit_signals: list[str] | None = None,
    idempotent: bool = False,
    params_model: type | None = None,
    params_schema: dict | None = None,
):
    """Build and validate a :class:`imperal_sdk.views.spec.CommandDecl`."""
    from imperal_sdk.views.spec import CommandDecl

    resolved_schema = dict(params_schema or {})
    if params_model is not None and hasattr(params_model, "model_json_schema"):
        resolved_schema = params_model.model_json_schema()

    resolved_title = (title or "").strip() or name.replace("_", " ").title()
    if isinstance(confirm, str):
        resolved_confirm: str | None = confirm.strip() or None
    elif confirm is True:
        resolved_confirm = (confirm_message or f"Confirm {resolved_title}?").strip()
    elif confirm_message:
        resolved_confirm = confirm_message.strip() or None
    else:
        resolved_confirm = None

    return CommandDecl(
        name=name,
        title=resolved_title,
        description=description,
        action_type=action_type,  # type: ignore[arg-type]
        scopes=list(scopes or []),
        confirm=resolved_confirm,
        shortcut=shortcut,
        refresh_views=list(refresh_views or []),
        emit_signals=list(emit_signals or []),
        idempotent=bool(idempotent),
        params_schema=resolved_schema or None,
    )


def wrap_command_handler(
    func: Callable,
    decl: Any,
    params_model: type | None = None,
) -> Callable:
    """Wrap a sync/async ``@ext.command`` function with Pydantic validation and CommandResult normalization."""
    from imperal_sdk.views.spec import CommandResult

    async def wrapper(ctx, **params):
        call_kwargs = params
        if params_model is not None and hasattr(params_model, "model_validate"):
            validated = params_model.model_validate(params)
            call_kwargs = validated.model_dump()
        if asyncio.iscoroutinefunction(func):
            result = await func(ctx, **call_kwargs)
        else:
            result = await asyncio.to_thread(func, ctx, **call_kwargs)
        if isinstance(result, CommandResult):
            out = result.to_dict()
            if decl.refresh_views and not out.get("refresh_views"):
                out["refresh_views"] = list(decl.refresh_views)
            return out
        return result

    return wrapper
