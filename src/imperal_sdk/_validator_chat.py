# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Chat-function & AST validation rules (V4-V7, V10-V11, V16-V20, V23-V24, V32-V33)."""
from __future__ import annotations

import ast
import inspect
import os
import re

from imperal_sdk._validator_models import (
    VALID_ACTION_TYPES,
    ValidationIssue,
    ValidationReport,
    _FN_PREFIX,
    _ext_functions,
    _is_basemodel_subclass,
    _looks_like_action_result,
    _resolve_hints,
)


class _SkeletonAccessVisitor(ast.NodeVisitor):
    """AST visitor catching direct ``ctx.skeleton`` attribute access in handlers."""

    def __init__(self) -> None:
        self.hits: list[int] = []

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "skeleton":
            inner = node.value
            if isinstance(inner, ast.Name) and inner.id == "ctx":
                self.hits.append(node.lineno)
        self.generic_visit(node)


def check_chat_function_rules(
    report: ValidationReport,
    app_id: str,
    functions: dict,
) -> None:
    """Validate V4, V5, V6, V10, V11 across all registered @chat.function defs."""
    for fname, fdef in functions.items():
        action_type = getattr(fdef, "action_type", "")
        if action_type not in VALID_ACTION_TYPES:
            report.issues.append(ValidationIssue(
                rule="V4", level="ERROR",
                message=(
                    f"@chat.function '{fname}' must have explicit action_type "
                    f"('read', 'write', or 'destructive'), got '{action_type}'"
                ),
                fix=f"Add action_type='read' (or 'write'/'destructive') to @chat.function('{fname}')",
            ))

        func = getattr(fdef, "func", None)
        if func:
            v5_hints = _resolve_hints(func)
            v5_ret = v5_hints.get("return")
            v5_raw = getattr(func, "__annotations__", {}).get("return", "")
            v5_ok = _looks_like_action_result(v5_ret) or (
                v5_ret is None and "ActionResult" in str(v5_raw)
            )
            if not v5_ok:
                report.issues.append(ValidationIssue(
                    rule="V5", level="ERROR",
                    message=f"@chat.function '{fname}' must return ActionResult",
                    fix="Add return type annotation: -> ActionResult",
                ))

            sig = inspect.signature(func)
            params_list = [
                p for p in sig.parameters.values()
                if p.name not in ("ctx", "self")
            ]
            v6_hints = _resolve_hints(func)
            has_pydantic_param = False
            for p in params_list:
                resolved = v6_hints.get(p.name, p.annotation)
                if resolved is inspect.Parameter.empty:
                    continue
                if _is_basemodel_subclass(resolved):
                    has_pydantic_param = True
                    break
            if params_list and not has_pydantic_param:
                report.issues.append(ValidationIssue(
                    rule="V6", level="WARN",
                    message=f"@chat.function '{fname}' params should be a Pydantic BaseModel subclass",
                    fix=(
                        f"Create a Pydantic model for params: "
                        f"class {fname.title().replace('_', '')}Params(BaseModel): ..."
                    ),
                ))

        event = getattr(fdef, "event", "")
        if action_type in ("write", "destructive") and not event:
            short_name = fname[len(_FN_PREFIX):] if fname.startswith(_FN_PREFIX) else fname
            suggested_event = f"{app_id}.{short_name}"
            report.issues.append(ValidationIssue(
                rule="V10", level="WARN",
                message=f"@chat.function '{fname}' (action_type='{action_type}') has no event=",
                fix=f"Add event='{suggested_event}' to the decorator",
            ))

        if func and not getattr(func, "__doc__", None):
            report.issues.append(ValidationIssue(
                rule="V11", level="WARN",
                message=f"@chat.function '{fname}' missing docstring",
                fix="Add a docstring to the function",
            ))


def check_direct_llm_imports(report: ValidationReport, chat_extensions: dict) -> None:
    """V7: disallow direct ``import anthropic/openai`` in extension modules."""
    for ce in chat_extensions.values():
        tool_func = getattr(ce, "_entry_func", None) or getattr(ce, "_handle", None)
        if not tool_func:
            continue
        try:
            source = inspect.getsource(inspect.getmodule(tool_func))
            for banned in ("import anthropic", "import openai", "from anthropic", "from openai"):
                if banned in source:
                    report.issues.append(ValidationIssue(
                        rule="V7", level="ERROR",
                        message=f"Direct '{banned}' found. Use ctx.ai or get_llm_provider() instead",
                        fix="Replace direct LLM imports with ctx.ai.complete() or get_llm_provider()",
                    ))
                    break
        except (TypeError, OSError):
            pass


def check_chat_contract_rules(
    report: ValidationReport,
    app_id: str,
    chat_extensions: dict,
    actions_explicit: bool,
) -> None:
    """Validate V16-V20 typed-dispatch contract rules on @chat.function defs."""
    for chat_tool_name, chat_ext in (chat_extensions or {}).items():
        for fn_name, fn_def in _ext_functions(chat_ext).items():
            if fn_name.startswith("__"):
                continue
            fn_desc = (getattr(fn_def, "description", "") or "").strip()
            if len(fn_desc) < 20:
                report.issues.append(ValidationIssue(
                    rule="V16", level="ERROR",
                    message=(
                        f"@chat.function {fn_name!r} (tool {chat_tool_name}) "
                        f"description must be ≥20 chars (got len={len(fn_desc)})"
                    ),
                    fix=(
                        "Set @chat.function(description='...') to a sentence "
                        "describing inputs, outputs, and when to use it. The "
                        "LLM uses this to choose tools."
                    ),
                ))

            if getattr(fn_def, "_pydantic_model", None) is None:
                report.issues.append(ValidationIssue(
                    rule="V17", level="ERROR",
                    message=(
                        f"@chat.function {fn_name!r} must declare a Pydantic "
                        f"BaseModel param (V17 — no **kwargs, no Any)"
                    ),
                    fix=(
                        "Define `class XParams(BaseModel): ...` and use it as "
                        "the typed handler arg: `async def fn(ctx, params: XParams)`. "
                        "SDK auto-derives params schema from the model."
                    ),
                ))

            hints = _resolve_hints(fn_def.func)
            ret = hints.get("return") if hints else None
            if ret is None:
                ret = (getattr(fn_def.func, "__annotations__", {}) or {}).get("return")
            ok = (
                _looks_like_action_result(ret)
                or _is_basemodel_subclass(ret)
                or getattr(fn_def, "_return_model", None) is not None
            )
            if not ok:
                report.issues.append(ValidationIssue(
                    rule="V18", level="ERROR",
                    message=(
                        f"@chat.function {fn_name!r} must declare a typed return "
                        f"annotation: ``-> ActionResult`` (or subclass / Pydantic model)"
                    ),
                    fix=(
                        "Annotate the handler return as ``-> ActionResult``. "
                        "Platform reads return_schema from manifest for typed dispatch."
                    ),
                ))

    if not actions_explicit:
        report.issues.append(ValidationIssue(
            rule="V19", level="ERROR",
            message=f"Extension {app_id!r} must set actions_explicit=True",
            fix=(
                "Set Extension(actions_explicit=True). Declares that every "
                "write/destructive @chat.function is chain-callable as a typed "
                "structured call — closes the chain-planner BYOLLM-router gap."
            ),
        ))
    else:
        for _chat_tool_name, chat_ext in (chat_extensions or {}).items():
            for fn_name, fn_def in _ext_functions(chat_ext).items():
                if fn_name.startswith("__"):
                    continue
                fn_action = getattr(fn_def, "action_type", "read")
                fn_chain = getattr(fn_def, "chain_callable", True)
                if fn_action in ("write", "destructive") and not fn_chain:
                    report.issues.append(ValidationIssue(
                        rule="V19", level="ERROR",
                        message=(
                            f"@chat.function {fn_name!r} (action_type={fn_action}) "
                            f"must have chain_callable=True under actions_explicit=True"
                        ),
                        fix=(
                            "Default is True for writes — only set chain_callable=False "
                            "if you genuinely need LLM-router routing (very rare)."
                        ),
                    ))

    for _chat_tool_name, chat_ext in (chat_extensions or {}).items():
        for fn_name, fn_def in _ext_functions(chat_ext).items():
            if fn_name.startswith("__"):
                continue
            fn_action20 = getattr(fn_def, "action_type", "read")
            fn_effects20 = getattr(fn_def, "effects", []) or []
            if fn_action20 in ("write", "destructive") and not fn_effects20:
                report.issues.append(ValidationIssue(
                    rule="V20", level="WARN",
                    message=(
                        f"@chat.function {fn_name!r} ({fn_action20}) "
                        f"should declare effects=['create:resource'] etc."
                    ),
                    fix=(
                        "Pass effects=['create:note'] or ['delete:folder'] etc. "
                        "Advisory declared-intent metadata (not consumed by the "
                        "kernel today; retained for extension convention)."
                    ),
                ))


def check_skeleton_access_ast(report: ValidationReport, chat_extensions: dict) -> None:
    """V24-AST: handler bodies must NOT access ``ctx.skeleton.*``."""
    for _chat_tool_name, chat_ext in (chat_extensions or {}).items():
        for fn_name, fn_def in _ext_functions(chat_ext).items():
            if fn_name.startswith("__"):
                continue
            try:
                src = inspect.getsource(fn_def.func)
            except (OSError, TypeError):
                continue
            try:
                tree = ast.parse(inspect.cleandoc(src) if src.lstrip() != src else src)
            except SyntaxError:
                continue
            visitor = _SkeletonAccessVisitor()
            visitor.visit(tree)
            if visitor.hits:
                report.issues.append(ValidationIssue(
                    rule="V24-AST", level="ERROR",
                    message=(
                        f"@chat.function {fn_name!r} accesses ctx.skeleton at "
                        f"line(s) {visitor.hits} — forbidden. Skeleton is the "
                        f"LLM context cache (read by router/narrator), not a "
                        f"data source."
                    ),
                    fix=(
                        "Use ctx.api.<...>() to fetch from the real backend. "
                        "Skeleton is updated AFTER actions via @ext.skeleton "
                        "refresh functions, not read inline by handlers."
                    ),
                ))


def _v23_v24_check_data_model_presence(report, extensions, functions) -> None:
    """Apply V23 (read) + V24 (write/destructive) ``data_model`` rules to each
    @chat.function in the given functions dict (name -> FunctionDef)."""
    v23_severity = os.environ.get("IMPERAL_VALIDATOR_V23_SEVERITY", "error").lower()
    v23_level = "WARN" if v23_severity == "warn" else "ERROR"
    for fn_name, fn_def in (functions or {}).items():
        action_type = getattr(fn_def, "action_type", "read")
        return_model = getattr(fn_def, "_return_model", None)
        if return_model is not None:
            continue
        if action_type == "read":
            if getattr(fn_def, "_ui_builder", False):
                continue
            report.issues.append(ValidationIssue(
                rule="V23", level=v23_level,
                message=(
                    f"@chat.function {fn_name!r} (action_type=read) is "
                    f"missing data_model declaration. Read tools must "
                    f"declare typed return shape so the platform can "
                    f"validate $REF paths and prevent naming drift."
                ),
                fix=(
                    "Add `data_model=YourEntityRecord` kwarg to the "
                    "@chat.function decorator OR change return annotation "
                    "to `-> ActionResult[YourEntityRecord]`. Define "
                    "YourEntityRecord as a Pydantic BaseModel with field "
                    "names mirroring your input *Params model for "
                    "round-trip symmetry."
                ),
            ))
        elif action_type in ("write", "destructive"):
            report.issues.append(ValidationIssue(
                rule="V24", level="WARN",
                message=(
                    f"@chat.function {fn_name!r} (action_type="
                    f"{action_type}) lacks data_model declaration. "
                    f"Recommended: typing write/destructive returns so "
                    f"narrator + audit ledger see the resulting entity "
                    f"shape."
                ),
                fix=(
                    "Add `data_model=YourEntityRecord` kwarg or use "
                    "`-> ActionResult[YourEntityRecord]` return annotation."
                ),
            ))


def check_structured_error_codes_and_names(
    report: ValidationReport,
    app_id: str,
    chat_extensions: dict,
) -> None:
    """V32 (structured error codes) & V33 (64-char provider tool-name cap)."""
    try:
        for _tool_name, chat_ext in (chat_extensions or {}).items():
            fns = getattr(chat_ext, "_functions", {}) or {}
            for fn_name, fn_def in fns.items():
                handler = getattr(fn_def, "handler", None) or getattr(fn_def, "fn", None) or fn_def
                try:
                    src = inspect.getsource(handler)
                except (OSError, TypeError):
                    continue
                for m in re.finditer(r"ActionResult\s*\.\s*error\s*\(", src):
                    window = src[m.end():m.end() + 400]
                    if "code=" not in window.split("ActionResult")[0]:
                        report.issues.append(ValidationIssue(
                            rule="V32", level="WARN",
                            message=(
                                f"{fn_name}: ActionResult.error(...) without a "
                                f"structured code= — the kernel will stamp "
                                f"EXT_UNSTRUCTURED_ERROR"
                            ),
                            fix=(
                                "Pass code= with a platform taxonomy code "
                                "(imperal_sdk.chat.error_codes) or an "
                                "app-declared code (^[A-Z][A-Z0-9_]{2,63}$); "
                                "keep the message as plain prose — never fold "
                                "the code into the text."
                            ),
                        ))
                        break
    except Exception:
        pass

    try:
        app_id33 = str(app_id or "")
        for _tool_name, chat_ext in (chat_extensions or {}).items():
            fns = getattr(chat_ext, "_functions", {}) or {}
            for fn_name in fns:
                llm_name = f"{app_id33}__{fn_name}"
                if len(llm_name) > 64:
                    report.issues.append(ValidationIssue(
                        rule="V33", level="WARN",
                        message=(
                            f"{fn_name}: LLM-facing name '{llm_name}' is "
                            f"{len(llm_name)} chars — over the 64-char "
                            f"provider cap; the kernel will alias it"
                        ),
                        fix=(
                            "Shorten the tool name (or the app_id) so "
                            "len(app_id) + 2 + len(tool) <= 64. The kernel "
                            "alias keeps it working, but the model sees a "
                            "hash-suffixed alias instead of your real name."
                        ),
                    ))
    except Exception:
        pass
