# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Shared models, constants, and PEP 563 annotation helpers for the extension validator."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

APP_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+")
VALID_ACTION_TYPES = {"read", "write", "destructive"}
_FN_PREFIX = "fn_"


def _resolve_hints(func) -> dict:
    """Return ``typing.get_type_hints(func)`` or ``{}`` on failure.

    Never raises. Failures are silent - callers fall back to raw
    ``__annotations__`` when the hint dict is missing the key they need.
    """
    try:
        import typing
        return typing.get_type_hints(func)
    except Exception:
        return {}


def _looks_like_action_result(value) -> bool:
    """True iff ``value`` is the ActionResult class or a subclass of it.

    Accepts class references (after PEP 563 resolution) AND string
    annotations (pre-resolution fallback). Substring match on 'ActionResult'
    is intentionally lenient - subclasses, aliased re-exports, and
    typing.Union / Optional wrappers are all acceptable.
    """
    if value is None:
        return False
    try:
        from imperal_sdk.chat.action_result import ActionResult as _AR
        if isinstance(value, type) and issubclass(value, _AR):
            return True
    except Exception:
        pass
    if "ActionResult" in str(value):
        return True
    return False


def _is_basemodel_subclass(value) -> bool:
    """True iff ``value`` is a Pydantic BaseModel subclass (post-resolution)."""
    if not isinstance(value, type):
        return False
    try:
        from pydantic import BaseModel
        return issubclass(value, BaseModel)
    except (TypeError, ImportError):
        return False


def _ext_functions(chat_ext) -> dict:
    """Return the registered functions mapping of a ChatExtension."""
    funcs = getattr(chat_ext, "functions", None)
    if funcs is None:
        funcs = getattr(chat_ext, "_functions", {})
    return funcs or {}


@dataclass
class ValidationIssue:
    """A single validation issue."""

    rule: str       # "V1", "V2", etc.
    level: str      # "ERROR", "WARN", "INFO"
    message: str
    file: str = ""
    line: int = 0
    fix: str = ""

    def get(self, key: str, default=None):
        """Dict-style .get() for compatibility with manifest-rule consumers.

        Aliases:
          ``severity`` -> ``level``   (manifest rules use "severity" key)
          ``detail``   -> ``message`` (manifest rules use "detail" key)
        All other keys map to the matching attribute name.
        """
        _ALIASES = {"severity": "level", "detail": "message"}
        attr = _ALIASES.get(key, key)
        return getattr(self, attr, default)


@dataclass
class ValidationReport:
    """Result of validating an extension."""

    app_id: str
    version: str
    issues: list[ValidationIssue] = field(default_factory=list)
    function_count: int = 0
    tool_count: int = 0
    event_count: int = 0

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.level == "ERROR"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.level == "WARN"]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


__all__ = [
    "APP_ID_PATTERN",
    "SEMVER_PATTERN",
    "VALID_ACTION_TYPES",
    "_FN_PREFIX",
    "_resolve_hints",
    "_looks_like_action_result",
    "_is_basemodel_subclass",
    "_ext_functions",
    "ValidationIssue",
    "ValidationReport",
]
