# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Canonical Zero-Worker ViewSpec & CommandResult module (``imperal_sdk.view_spec``).

Single source of truth for declarative Zero-Worker UI manifests (Master Spec v1.1
§5.2 / Phase 2). Re-exports all Pydantic contracts and Draft 2020-12 JSON Schemas
from :mod:`imperal_sdk.views.spec` and :mod:`imperal_sdk.views.projection`, plus
ergonomic Python builders so extensions build validated ``ViewSpec`` and
``CommandResult`` objects without duplicating schema definitions.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from imperal_sdk.views.projection import BudgetLines, project_view_to_text
from imperal_sdk.views.spec import (
    COMMAND_RESULT_SCHEMA,
    VIEW_PRIORITIES,
    VIEW_SKELETON_VARIANTS,
    VIEW_SPEC_SCHEMA,
    CommandActionType,
    CommandDecl,
    CommandResult,
    ViewAction,
    ViewActionScope,
    ViewActionVariant,
    ViewBlock,
    ViewBlockKind,
    ViewColumn,
    ViewColumnKind,
    ViewField,
    ViewFieldKind,
    ViewLayout,
    ViewPriority,
    ViewRefreshMode,
    ViewSkeletonHint,
    ViewSkeletonVariant,
    ViewSource,
    ViewSourceKind,
    ViewSpec,
    get_command_result_schema,
    get_view_spec_schema,
)


def store_source(
    collection: str,
    *,
    filters: dict[str, Any] | None = None,
    sort: str | None = None,
    limit: int | None = None,
) -> ViewSource:
    """Build a Zero-Worker ``ViewSource`` bound directly to a Gateway Store collection."""
    return ViewSource(
        kind="store",
        collection=collection,
        filters=dict(filters) if filters else {},
        sort=sort,
        limit=limit,
    )


def command_source(
    command: str,
    *,
    filters: dict[str, Any] | None = None,
    limit: int | None = None,
) -> ViewSource:
    """Build a ``ViewSource`` backed by a read-only ``@ext.command``."""
    return ViewSource(
        kind="command",
        command=command,
        filters=dict(filters) if filters else {},
        limit=limit,
    )


def signal_source(signal_key: str) -> ViewSource:
    """Build a ``ViewSource`` bound to a Gateway signal key."""
    return ViewSource(kind="signal", signal_key=signal_key)


def static_source(data: Any) -> ViewSource:
    """Build a ``ViewSource`` with inline static data (0 worker invocations)."""
    return ViewSource(kind="static", data=data)


def table_view(
    view_id: str,
    title: str,
    *,
    source: ViewSource,
    columns: Sequence[ViewColumn | Mapping[str, Any]],
    actions: Sequence[ViewAction | Mapping[str, Any]] = (),
    slot: str = "center",
    refresh: ViewRefreshMode = "on_signal",
    refresh_signals: Sequence[str] = (),
    priority: ViewPriority = "normal",
    skeleton: ViewSkeletonHint | Mapping[str, Any] | None = None,
    **extra: Any,
) -> ViewSpec:
    """Build a validated Zero-Worker table ``ViewSpec``."""
    return ViewSpec(
        view_id=view_id,
        title=title,
        slot=slot,
        layout="table",
        source=source,
        columns=[c if isinstance(c, ViewColumn) else ViewColumn.model_validate(c) for c in columns],
        actions=[a if isinstance(a, ViewAction) else ViewAction.model_validate(a) for a in actions],
        refresh=refresh,
        refresh_signals=list(refresh_signals),
        priority=priority,
        skeleton=(
            skeleton
            if isinstance(skeleton, ViewSkeletonHint) or skeleton is None
            else ViewSkeletonHint.model_validate(skeleton)
        ),
        **extra,
    )


def list_view(
    view_id: str,
    title: str,
    *,
    source: ViewSource,
    columns: Sequence[ViewColumn | Mapping[str, Any]] = (),
    actions: Sequence[ViewAction | Mapping[str, Any]] = (),
    slot: str = "center",
    refresh: ViewRefreshMode = "on_signal",
    refresh_signals: Sequence[str] = (),
    priority: ViewPriority = "normal",
    skeleton: ViewSkeletonHint | Mapping[str, Any] | None = None,
    **extra: Any,
) -> ViewSpec:
    """Build a validated Zero-Worker list ``ViewSpec``."""
    return ViewSpec(
        view_id=view_id,
        title=title,
        slot=slot,
        layout="list",
        source=source,
        columns=[c if isinstance(c, ViewColumn) else ViewColumn.model_validate(c) for c in columns],
        actions=[a if isinstance(a, ViewAction) else ViewAction.model_validate(a) for a in actions],
        refresh=refresh,
        refresh_signals=list(refresh_signals),
        priority=priority,
        skeleton=(
            skeleton
            if isinstance(skeleton, ViewSkeletonHint) or skeleton is None
            else ViewSkeletonHint.model_validate(skeleton)
        ),
        **extra,
    )


def form_view(
    view_id: str,
    title: str,
    *,
    fields: Sequence[ViewField | Mapping[str, Any]],
    actions: Sequence[ViewAction | Mapping[str, Any]] = (),
    source: ViewSource | None = None,
    slot: str = "center",
    priority: ViewPriority = "normal",
    skeleton: ViewSkeletonHint | Mapping[str, Any] | None = None,
    **extra: Any,
) -> ViewSpec:
    """Build a validated Zero-Worker form ``ViewSpec``."""
    return ViewSpec(
        view_id=view_id,
        title=title,
        slot=slot,
        layout="form",
        source=source,
        fields=[f if isinstance(f, ViewField) else ViewField.model_validate(f) for f in fields],
        actions=[a if isinstance(a, ViewAction) else ViewAction.model_validate(a) for a in actions],
        priority=priority,
        skeleton=(
            skeleton
            if isinstance(skeleton, ViewSkeletonHint) or skeleton is None
            else ViewSkeletonHint.model_validate(skeleton)
        ),
        **extra,
    )


def dashboard_view(
    view_id: str,
    title: str,
    *,
    blocks: Sequence[ViewBlock | Mapping[str, Any]],
    actions: Sequence[ViewAction | Mapping[str, Any]] = (),
    slot: str = "center",
    refresh: ViewRefreshMode = "on_signal",
    refresh_signals: Sequence[str] = (),
    priority: ViewPriority = "normal",
    skeleton: ViewSkeletonHint | Mapping[str, Any] | None = None,
    **extra: Any,
) -> ViewSpec:
    """Build a validated multi-block Zero-Worker dashboard ``ViewSpec``."""
    return ViewSpec(
        view_id=view_id,
        title=title,
        slot=slot,
        layout="dashboard",
        blocks=[b if isinstance(b, ViewBlock) else ViewBlock.model_validate(b) for b in blocks],
        actions=[a if isinstance(a, ViewAction) else ViewAction.model_validate(a) for a in actions],
        refresh=refresh,
        refresh_signals=list(refresh_signals),
        priority=priority,
        skeleton=(
            skeleton
            if isinstance(skeleton, ViewSkeletonHint) or skeleton is None
            else ViewSkeletonHint.model_validate(skeleton)
        ),
        **extra,
    )


def command_result(
    message: str = "",
    *,
    ok: bool = True,
    data: Any = None,
    error: str | None = None,
    refresh_views: Sequence[str] = (),
    navigate_to: str | None = None,
    emit_signals: Mapping[str, Any] | None = None,
    file_refs: Sequence[str] = (),
    effects: Sequence[dict[str, Any]] = (),
) -> CommandResult:
    """Build a validated ``CommandResult`` carrying data + client effects."""
    return CommandResult(
        ok=ok,
        message=message,
        data=data,
        error=error,
        refresh_views=list(refresh_views),
        navigate_to=navigate_to,
        emit_signals=dict(emit_signals) if emit_signals else {},
        file_refs=list(file_refs),
        effects=list(effects),
    )


def validate_view_spec(payload: Mapping[str, Any] | ViewSpec) -> ViewSpec:
    """Validate a raw dict or ``ViewSpec`` against the canonical contract."""
    if isinstance(payload, ViewSpec):
        return payload
    return ViewSpec.model_validate(payload)


def validate_command_result(payload: Mapping[str, Any] | CommandResult) -> CommandResult:
    """Validate a raw dict or ``CommandResult`` against the canonical contract."""
    if isinstance(payload, CommandResult):
        return payload
    return CommandResult.model_validate(payload)


__all__ = [
    "BudgetLines",
    "COMMAND_RESULT_SCHEMA",
    "CommandActionType",
    "CommandDecl",
    "CommandResult",
    "VIEW_PRIORITIES",
    "VIEW_SKELETON_VARIANTS",
    "VIEW_SPEC_SCHEMA",
    "ViewAction",
    "ViewActionScope",
    "ViewActionVariant",
    "ViewBlock",
    "ViewBlockKind",
    "ViewColumn",
    "ViewColumnKind",
    "ViewField",
    "ViewFieldKind",
    "ViewLayout",
    "ViewPriority",
    "ViewRefreshMode",
    "ViewSkeletonHint",
    "ViewSkeletonVariant",
    "ViewSource",
    "ViewSourceKind",
    "ViewSpec",
    "command_result",
    "command_source",
    "dashboard_view",
    "form_view",
    "get_command_result_schema",
    "get_view_spec_schema",
    "list_view",
    "project_view_to_text",
    "signal_source",
    "static_source",
    "store_source",
    "table_view",
    "validate_command_result",
    "validate_view_spec",
]
