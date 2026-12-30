# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Extension validator - checks V1-V24 + V31-V36 rules.

Used by ``imperal validate`` CLI and the Dev Portal publish gate.
Returns structured report with errors, warnings, and info.

Rule implementations are modularized across internal submodules:
  - ``_validator_models``   - dataclasses, patterns, PEP 563 annotation helpers
  - ``_validator_chat``     - chat function, AST, and typed return rules
  - ``_validator_contract`` - icon SVG, lifecycle, scope, file_sink, zero-worker rules
"""
from __future__ import annotations

from imperal_sdk._validator_chat import (
    _SkeletonAccessVisitor,
    _v23_v24_check_data_model_presence,
    check_chat_contract_rules,
    check_chat_function_rules,
    check_direct_llm_imports,
    check_skeleton_access_ast,
    check_structured_error_codes_and_names,
)
from imperal_sdk._validator_contract import (
    check_declared_scopes,
    check_file_sinks,
    check_icon_svg,
    check_lifecycle_signatures,
    check_system_allowlist,
    check_zero_worker_integrity,
)
from imperal_sdk._validator_models import (
    APP_ID_PATTERN,
    SEMVER_PATTERN,
    VALID_ACTION_TYPES,
    ValidationIssue,
    ValidationReport,
    _FN_PREFIX,
    _ext_functions,
    _is_basemodel_subclass,
    _looks_like_action_result,
    _resolve_hints,
)

_SYNTHETIC_PREFIXES = ("__panel__", "__widget__", "__tray__", "__menu__", "__webhook__")


def _check_core_identity_and_metadata(
    report: ValidationReport,
    ext,
    app_id: str,
    version: str,
    tools: dict,
    chat_extensions: dict,
) -> None:
    """Validate V1-V3, V8-V9, V12-V15 core extension metadata rules."""
    # V1: app_id format - must be [a-z0-9][a-z0-9-]*[a-z0-9], min 2 chars
    if not app_id or not APP_ID_PATTERN.match(app_id):
        safe = app_id.lower().replace(" ", "-") if app_id else ""
        fix_msg = f"Change app_id to '{safe}'" if safe else "Set app_id to a valid lowercase identifier"
        report.issues.append(ValidationIssue(
            rule="V1", level="ERROR",
            message=f"app_id '{app_id}' must match [a-z0-9][a-z0-9-]*[a-z0-9] (2+ chars, no uppercase)",
            fix=fix_msg,
        ))

    # V2: version must be semver
    if not version or not SEMVER_PATTERN.match(version):
        report.issues.append(ValidationIssue(
            rule="V2", level="ERROR",
            message=f"version '{version}' must be valid semver (e.g. '1.0.0')",
            fix="Set version to a valid semver string",
        ))

    # V3: must have at least one @ext.tool or ChatExtension
    if not tools and not chat_extensions:
        report.issues.append(ValidationIssue(
            rule="V3", level="ERROR",
            message="Extension must have at least one @ext.tool or ChatExtension",
            fix="Add a @ext.tool or create a ChatExtension",
        ))

    # V8: imperal.json manifest check - filesystem only, warn in runtime validation
    report.issues.append(ValidationIssue(
        rule="V8", level="WARN",
        message="Cannot verify imperal.json manifest (runtime validation)",
        fix="Run 'imperal validate ./extension' from CLI for full filesystem check",
    ))

    # V9: missing @ext.health_check
    if getattr(ext, "_health_check", None) is None:
        report.issues.append(ValidationIssue(
            rule="V9", level="WARN",
            message="No @ext.health_check registered",
            fix="Add @ext.health_check decorator to a health check function",
        ))

    # V12: no on_install lifecycle hook
    lifecycle = getattr(ext, "_lifecycle", {})
    if "on_install" not in lifecycle:
        report.issues.append(ValidationIssue(
            rule="V12", level="INFO",
            message="No @ext.on_install lifecycle hook",
            fix="Consider adding @ext.on_install for first-time setup",
        ))

    # V13: skeleton refresh/alert naming convention
    all_tools = getattr(ext, "_tools", {})
    for tool_name in all_tools.keys():
        if not isinstance(tool_name, str):
            continue
        if tool_name.startswith("refresh_") and not tool_name.startswith("skeleton_refresh_"):
            suggested = tool_name[len("refresh_"):]
            report.issues.append(ValidationIssue(
                rule="V13", level="WARN",
                message=(
                    f"Tool {tool_name!r} looks like a skeleton refresh but lacks "
                    f"the 'skeleton_refresh_' prefix required by the platform's "
                    f"auto-derive convention"
                ),
                fix=(
                    f"Rename to 'skeleton_refresh_{suggested}' OR use "
                    f"@ext.skeleton({suggested!r}) decorator which applies the "
                    f"convention automatically"
                ),
            ))
        if tool_name.startswith("alert_") and not tool_name.startswith("skeleton_alert_"):
            suggested = tool_name[len("alert_"):]
            report.issues.append(ValidationIssue(
                rule="V13", level="INFO",
                message=(
                    f"Tool {tool_name!r} looks like a skeleton alert but lacks "
                    f"the 'skeleton_alert_' prefix"
                ),
                fix=(
                    f"Rename to 'skeleton_alert_{suggested}' so the platform "
                    f"auto-wires it when refresh section has alert_on_change=True"
                ),
            ))

    # V14 - extension description >= 40 chars, != app_id
    description = getattr(ext, "description", "") or ""
    if not description or len(description.strip()) < 40 or description.strip() == app_id:
        report.issues.append(ValidationIssue(
            rule="V14", level="ERROR",
            message=(
                f"Extension {app_id!r} description must be ≥40 chars and "
                f"≠ app_id (got len={len(description)}, value={description!r:.40})"
            ),
            fix=(
                "Set Extension(description=...) to a sentence describing what "
                "the extension does. Webbee shows this in 'what can you do?' — "
                "without it the user sees a bare slug."
            ),
        ))

    # V15 - extension display_name >= 3 chars, != app_id
    display_name = getattr(ext, "display_name", "") or ""
    if not display_name or len(display_name.strip()) < 3:
        report.issues.append(ValidationIssue(
            rule="V15", level="ERROR",
            message=(
                f"Extension {app_id!r} display_name must be ≥3 chars "
                f"(got len={len(display_name)}, value={display_name!r})"
            ),
            fix=(
                "Set Extension(display_name='Notes') — human-readable, "
                "NOT the slug."
            ),
        ))
    elif display_name.strip() == app_id:
        report.issues.append(ValidationIssue(
            rule="V15", level="ERROR",
            message=(
                f"Extension display_name {display_name!r} verbatim equals "
                f"app_id {app_id!r} — provide human-readable name "
                f"(e.g. 'Notes' for app_id='notes')"
            ),
            fix="Use 'Notes' instead of 'notes', 'Mail Inbox' instead of 'mail-inbox', etc.",
        ))


def validate_extension(ext) -> ValidationReport:
    """Validate an Extension instance against V1-V24 + V31-V36 rules.

    Args:
        ext: An Extension instance (with app_id, version, tools, etc.)

    Returns:
        ValidationReport with all issues found.
    """
    app_id = getattr(ext, "app_id", "")
    version = getattr(ext, "version", "")
    report = ValidationReport(
        app_id=app_id or "unknown",
        version=version or "0.0.0",
    )

    all_tools = getattr(ext, "_tools", {})
    tools = {
        name: t for name, t in all_tools.items()
        if not any(name.startswith(p) for p in _SYNTHETIC_PREFIXES)
    }
    report.tool_count = len(tools)

    chat_extensions: dict = getattr(ext, "_chat_extensions", {}) or {}
    functions: dict = {}
    for ce in chat_extensions.values():
        functions.update(getattr(ce, "_functions", {}))
    report.function_count = len(functions)

    report.event_count = (
        sum(1 for f in functions.values() if getattr(f, "event", ""))
        + len(getattr(ext, "_event_handlers", []) or [])
    )

    # Core identity, lifecycle, skeleton naming, display metadata (V1-V3, V8-V9, V12-V15)
    _check_core_identity_and_metadata(report, ext, app_id, version, tools, chat_extensions)

    # Chat function rules & AST checks (V4-V7, V10-V11, V16-V20, V23-V24, V24-AST, V32-V33)
    check_chat_function_rules(report, app_id, functions)
    check_direct_llm_imports(report, chat_extensions)
    actions_explicit = getattr(ext, "actions_explicit", True)
    check_chat_contract_rules(report, app_id, chat_extensions, actions_explicit)
    check_skeleton_access_ast(report, chat_extensions)

    try:
        for _tool_name, chat_ext in chat_extensions.items():
            fns = getattr(chat_ext, "_functions", {}) or {}
            _v23_v24_check_data_model_presence(report, [ext], fns)
    except Exception:
        pass

    check_structured_error_codes_and_names(report, app_id, chat_extensions)

    # Platform & zero-worker contract checks (V21-V22, V31, V34-V36)
    icon_path = getattr(ext, "icon", "") or ""
    check_icon_svg(report, app_id, icon_path)
    check_lifecycle_signatures(report, getattr(ext, "_lifecycle", {}) or {})
    check_system_allowlist(report, ext)
    check_declared_scopes(report, ext)
    check_file_sinks(report, ext, tools, functions)
    check_zero_worker_integrity(report, ext, tools, functions)

    return report


# Re-export for consumers that import from imperal_sdk.validator directly.
# ``validate_manifest_dict`` lives in ``manifest_schema.py`` (avoids circular
# import at module load time - manifest_schema already defers its own
# ``ValidationIssue`` import inside the function body).
from imperal_sdk.manifest_schema import validate_manifest_dict  # noqa: E402,F401

__all__ = [
    "APP_ID_PATTERN",
    "SEMVER_PATTERN",
    "VALID_ACTION_TYPES",
    "ValidationIssue",
    "ValidationReport",
    "validate_extension",
    "validate_manifest_dict",
    "_FN_PREFIX",
    "_SkeletonAccessVisitor",
    "_ext_functions",
    "_is_basemodel_subclass",
    "_looks_like_action_result",
    "_resolve_hints",
    "_v23_v24_check_data_model_presence",
]
