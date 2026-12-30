# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Platform & zero-worker contract validation rules (V21-V22, V31, V34-V36)."""
from __future__ import annotations

import inspect
import os
import xml.etree.ElementTree as ET

from imperal_sdk._validator_models import ValidationIssue, ValidationReport

_LIFECYCLE_REQUIRED_KW = {
    "on_install": set(),
    "on_uninstall": set(),
    "on_refresh": {"message"},
    "on_upgrade": {"from_version"},
}


def check_icon_svg(report: ValidationReport, app_id: str, icon_path: str) -> None:
    """V21: required SVG marketplace icon with viewBox, <=100KB, no embedded raster."""
    if not icon_path:
        report.issues.append(ValidationIssue(
            rule="V21", level="ERROR",
            message=(
                f"Extension {app_id!r} must declare icon='icon.svg' "
                f"(V21 — required SVG marketplace icon)"
            ),
            fix=(
                "Add an icon.svg file to your extension dir + set "
                "Extension(icon='icon.svg'). Must be valid SVG with viewBox, "
                "max 100KB, no embedded base64 raster."
            ),
        ))
        return

    if not icon_path.lower().endswith(".svg"):
        report.issues.append(ValidationIssue(
            rule="V21", level="ERROR",
            message=f"Extension icon {icon_path!r} must be SVG (.svg extension)",
            fix="V21 — only SVG icons accepted. Convert raster to SVG.",
        ))
        return

    candidate = None
    for cand in (icon_path, os.path.join(os.getcwd(), icon_path)):
        if os.path.exists(cand):
            candidate = cand
            break
    if candidate is None:
        return

    try:
        sz = os.path.getsize(candidate)
    except OSError:
        sz = 0
    if sz > 100 * 1024:
        report.issues.append(ValidationIssue(
            rule="V21", level="ERROR",
            message=f"Icon {icon_path!r} is {sz} bytes — max 100KB",
            fix="Optimize SVG (remove metadata, simplify paths) or split assets.",
        ))
    try:
        tree = ET.parse(candidate)
        root = tree.getroot()
        local_tag = root.tag.rsplit("}", 1)[-1]
        if local_tag != "svg":
            report.issues.append(ValidationIssue(
                rule="V21", level="ERROR",
                message=f"Icon {icon_path!r} root element is <{local_tag}>, must be <svg>",
                fix="V21 — root element must be <svg>.",
            ))
        if not root.attrib.get("viewBox"):
            report.issues.append(ValidationIssue(
                rule="V21", level="ERROR",
                message=f"Icon {icon_path!r} missing viewBox attribute on <svg>",
                fix="V21 — viewBox required for multi-size rendering.",
            ))
        for img in root.iter():
            img_local = img.tag.rsplit("}", 1)[-1]
            if img_local != "image":
                continue
            href = (
                img.attrib.get("href")
                or img.attrib.get("{http://www.w3.org/1999/xlink}href")
                or ""
            )
            if href.startswith("data:image") and "base64" in href:
                report.issues.append(ValidationIssue(
                    rule="V21", level="ERROR",
                    message=(
                        f"Icon {icon_path!r} contains embedded base64 "
                        f"raster in <image href=...>"
                    ),
                    fix="V21 — pure SVG only, no embedded PNG/JPEG.",
                ))
                break
    except ET.ParseError as exc:
        report.issues.append(ValidationIssue(
            rule="V21", level="ERROR",
            message=f"Icon {icon_path!r} is not valid XML: {exc}",
            fix="V21 — must parse as well-formed SVG XML.",
        ))


def check_lifecycle_signatures(report: ValidationReport, lifecycle: dict) -> None:
    """V22: lifecycle hook signatures match SDK contract."""
    for hook_name, hook_def in (lifecycle or {}).items():
        required = _LIFECYCLE_REQUIRED_KW.get(hook_name)
        if required is None:
            continue
        try:
            sig = inspect.signature(hook_def.func)
            params = set(sig.parameters.keys())
            missing = required - params
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
            if missing and not has_var_kw:
                report.issues.append(ValidationIssue(
                    rule="V22", level="ERROR",
                    message=(
                        f"Lifecycle hook {hook_name!r} missing required kwargs: "
                        f"{sorted(missing)}."
                    ),
                    fix=(
                        f"Add {', '.join(sorted(missing))}=None to the hook signature, "
                        f"or accept **kwargs."
                    ),
                ))
        except (ValueError, TypeError):
            pass


def check_system_allowlist(report: ValidationReport, ext) -> None:
    """V31: ``system=True`` reserved for first-party platform extensions."""
    if not bool(getattr(ext, "system", False)):
        return
    author = (os.environ.get("IMPERAL_AUTHOR_ID") or "").strip()
    allowlist_raw = (os.environ.get("IMPERAL_FIRSTPARTY_AUTHOR_IDS") or "").strip()
    allowlist = {a.strip() for a in allowlist_raw.split(",") if a.strip()}
    if author and allowlist and author not in allowlist:
        report.issues.append(ValidationIssue(
            rule="V31", level="ERROR",
            message=(
                f"Extension(system=True) is reserved for first-party "
                f"platform extensions. Author {author!r} is not in the "
                f"first-party allowlist."
            ),
            fix=(
                "Drop ``system=True`` from your Extension(...) call. "
                "Your app will publish through the normal marketplace "
                "flow and users will install it explicitly."
            ),
        ))


def check_declared_scopes(report: ValidationReport, ext) -> None:
    """V34: scope surface declared, never wildcard."""
    try:
        declared = set()
        for cap in (getattr(ext, "capabilities", None) or []):
            if isinstance(cap, str) and cap.strip():
                declared.add(cap.strip())
        for tdef in (getattr(ext, "_tools", {}) or {}).values():
            for s in (getattr(tdef, "scopes", None) or []):
                if isinstance(s, str) and s.strip():
                    declared.add(s.strip())
        if not declared:
            is_system = bool(getattr(ext, "system", False))
            report.issues.append(ValidationIssue(
                rule="V34", level=("ERROR" if is_system else "WARN"),
                message=(
                    f"'{getattr(ext, 'app_id', '?')}' declares no capabilities "
                    f"and no per-tool scopes — the kernel falls back to a "
                    f"WILDCARD scope grant"
                    + (" (system apps must not ship wildcard)" if is_system else "")
                ),
                fix=(
                    "Add capabilities=[...] to Extension(...) (e.g. "
                    "'<domain>:read'/'<domain>:write') or scopes=[...] to each "
                    "@ext.tool, so the kernel enforces "
                    "tool.required_scopes ⊆ declared instead of wildcard."
                ),
            ))
    except Exception:
        pass


def check_file_sinks(
    report: ValidationReport,
    ext,
    tools: dict,
    functions: dict,
) -> None:
    """V35: every declared file_sink references a real tool of this app."""
    try:
        surface = set(tools.keys()) | set(functions.keys())
        for sink in (getattr(ext, "_file_sinks", {}) or {}).values():
            stool = str(getattr(sink, "tool", "") or "")
            if stool and stool not in surface:
                report.issues.append(ValidationIssue(
                    rule="V35", level="ERROR",
                    message=(
                        f"file_sink references unknown tool '{stool}' — not a "
                        f"tool of this app"
                    ),
                    fix=(
                        "Declare the tool with @ext.tool / @chat.function, or "
                        "fix the file_sink's tool name to an existing tool."
                    ),
                ))
    except Exception:
        pass


def check_zero_worker_integrity(
    report: ValidationReport,
    ext,
    tools: dict,
    functions: dict,
) -> None:
    """V36: zero-worker views/commands/declarative tray/menu referential integrity."""
    try:
        declared_views = getattr(ext, "_views", {}) or {}
        declared_cmds = getattr(ext, "_commands", {}) or {}
        callable_surface = set(tools.keys()) | set(functions.keys()) | set(declared_cmds.keys())

        for vid, vspec in declared_views.items():
            src = getattr(vspec, "source", None)
            if src is not None and getattr(src, "kind", None) == "command":
                cmd_name = getattr(src, "command", "") or ""
                if cmd_name and cmd_name not in callable_surface:
                    report.issues.append(ValidationIssue(
                        rule="V36", level="ERROR",
                        message=f"view '{vid}' source references unknown command '{cmd_name}'",
                        fix=(
                            "Declare the command with @ext.command / @ext.tool / @chat.function "
                            "or fix ViewSource.command."
                        ),
                    ))
            for act in (getattr(vspec, "actions", None) or []):
                acmd = getattr(act, "command", None)
                if acmd and acmd not in callable_surface:
                    report.issues.append(ValidationIssue(
                        rule="V36", level="ERROR",
                        message=(
                            f"view '{vid}' action '{getattr(act, 'id', '?')}' "
                            f"references unknown command '{acmd}'"
                        ),
                        fix=(
                            "Declare the command with @ext.command / @ext.tool / @chat.function "
                            "or update ViewAction.command."
                        ),
                    ))
            for blk in (getattr(vspec, "blocks", None) or []):
                bsrc = getattr(blk, "source", None)
                if bsrc is not None and getattr(bsrc, "kind", None) == "command":
                    bcmd = getattr(bsrc, "command", "") or ""
                    if bcmd and bcmd not in callable_surface:
                        report.issues.append(ValidationIssue(
                            rule="V36", level="ERROR",
                            message=(
                                f"view '{vid}' block '{getattr(blk, 'id', '?')}' "
                                f"references unknown command '{bcmd}'"
                            ),
                            fix="Declare the referenced command or fix ViewBlock.source.command.",
                        ))

        for tid, tdef in (getattr(ext, "_tray", {}) or {}).items():
            if getattr(tdef, "declarative", False):
                tvid = getattr(tdef, "view_id", None)
                if tvid and tvid not in declared_views:
                    report.issues.append(ValidationIssue(
                        rule="V36", level="ERROR",
                        message=f"declarative tray '{tid}' references unknown view_id '{tvid}'",
                        fix="Declare the target view via ext.view(...) or fix tray view_id.",
                    ))
                tcmd = getattr(tdef, "command", None)
                if tcmd and tcmd not in callable_surface:
                    report.issues.append(ValidationIssue(
                        rule="V36", level="ERROR",
                        message=f"declarative tray '{tid}' references unknown command '{tcmd}'",
                        fix="Declare the target command via @ext.command or fix tray command.",
                    ))

        for mid, mdef in (getattr(ext, "_menu_items", {}) or {}).items():
            if getattr(mdef, "declarative", False):
                mvid = getattr(mdef, "view_id", None)
                if mvid and mvid not in declared_views:
                    report.issues.append(ValidationIssue(
                        rule="V36", level="ERROR",
                        message=f"declarative menu_item '{mid}' references unknown view_id '{mvid}'",
                        fix="Declare the target view via ext.view(...) or fix menu_item view_id.",
                    ))
                mcmd = getattr(mdef, "command", None)
                if mcmd and mcmd not in callable_surface:
                    report.issues.append(ValidationIssue(
                        rule="V36", level="ERROR",
                        message=f"declarative menu_item '{mid}' references unknown command '{mcmd}'",
                        fix="Declare the target command via @ext.command or fix menu_item command.",
                    ))
    except Exception:
        pass
