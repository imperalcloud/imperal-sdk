"""Imperal SDK · UI base node & wire safety guards."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any
from urllib.parse import urlsplit

# P2-3: hard wire-safety caps so a worker UI tree can never DoS serialization
# or crash the browser renderer with stack bombs / multi-megabyte payloads.
MAX_UI_DEPTH = 32
MAX_UI_NODES = 2_000
MAX_UI_BYTES = 512 * 1024  # 512 KiB

_SAFE_URL_SCHEMES = frozenset({"https", "http"})
_SAFE_LINK_SCHEMES = frozenset({"https", "http", "mailto", "tel"})
_SAFE_CLASSNAME_RE = re.compile(r"^[A-Za-z0-9_:\-/\[\]\.\s]+$")
SAFE_CSS_LENGTH_PATTERN = r"^(?:auto|0|(?:[0-9]{1,4}(?:\.[0-9]{1,2})?)(?:px|rem|em|vh|dvh|svh|lvh|%|ch))$"
_SAFE_CSS_LENGTH_RE = re.compile(SAFE_CSS_LENGTH_PATTERN)


def validate_safe_url(
    url: str,
    *,
    field: str = "url",
    allow_mailto: bool = False,
) -> str:
    """Validate that a UI URL/href/src uses a safe scheme (P2-3 XSS/SSRF guard).

    Allows:
    - Relative paths starting with ``/`` (excluding protocol-relative ``//``)
      or anchor fragments starting with ``#``.
    - ``https://`` and ``http://`` URLs (plus ``mailto:`` / ``tel:`` for links
      when ``allow_mailto=True``).

    Rejects ``javascript:``, ``vbscript:``, ``data:``, ``file:``, control
    characters, and protocol-relative ``//`` bypasses.
    """
    if not isinstance(url, str):
        raise ValueError(f"{field}: URL must be a string")
    raw = url.strip()
    if not raw:
        return ""
    # Reject ASCII control characters (used to obfuscate `java\nscript:`).
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError(f"{field}: URL contains forbidden control characters")
    if raw.startswith("//"):
        raise ValueError(
            f"{field}: protocol-relative URL {raw!r} is forbidden; use https:// or a relative /path"
        )
    parsed = urlsplit(raw)
    if not parsed.scheme:
        # Relative path or fragment — reject bare `foo:bar` obfuscations that
        # urlsplit might leave schemeless if a colon appears before the first slash.
        first_slash = raw.find("/")
        first_colon = raw.find(":")
        if first_colon != -1 and (first_slash == -1 or first_colon < first_slash):
            raise ValueError(f"{field}: unsafe URL scheme in {raw!r}")
        return raw
    allowed = _SAFE_LINK_SCHEMES if allow_mailto else _SAFE_URL_SCHEMES
    scheme = parsed.scheme.lower()
    if scheme not in allowed:
        raise ValueError(
            f"{field}: forbidden URL scheme {scheme!r}; allowed: {sorted(allowed)}"
        )
    return raw


def validate_safe_classname(class_name: str, *, field: str = "className") -> str:
    """Reject CSS/attribute injection characters in className escape hatches."""
    if not class_name:
        return ""
    if not isinstance(class_name, str) or not _SAFE_CLASSNAME_RE.match(class_name):
        raise ValueError(
            f"{field}: invalid characters in className {class_name!r}"
        )
    return class_name


def validate_safe_css_length(value: str, *, field: str = "height") -> str:
    """Validate a bounded, injection-free CSS length value for skeleton/layout hints.

    Allows ``auto``, ``0``, or a non-negative number (up to 4 integer digits and
    2 fractional digits) with an explicit safe unit: ``px``, ``rem``, ``em``,
    ``vh``, ``dvh``, ``svh``, ``lvh``, ``%``, or ``ch``.

    Rejects CSS functions (``calc``, ``url``, ``var``, ``expression``), negative
    values, semicolons, quotes, HTML/JS characters, and control characters.
    """
    if not isinstance(value, str):
        raise ValueError(f"{field}: CSS length must be a string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field}: CSS length contains forbidden control characters")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 24 or not _SAFE_CSS_LENGTH_RE.match(cleaned):
        raise ValueError(
            f"{field}: invalid CSS length {value!r}; expected 'auto', '0', or a "
            "non-negative length with unit (px, rem, em, vh, dvh, svh, lvh, %, ch)"
        )
    return cleaned


class _SerializeState:
    __slots__ = ("nodes", "max_depth", "max_nodes")

    def __init__(self, max_depth: int = MAX_UI_DEPTH, max_nodes: int = MAX_UI_NODES):
        self.nodes = 0
        self.max_depth = max_depth
        self.max_nodes = max_nodes


def _serialize(v: Any, _depth: int = 0, _state: _SerializeState | None = None) -> Any:
    """Recursively serialize UINode/UIAction/UISignal/list/dict to JSON-safe types."""
    if _state is not None and _depth > _state.max_depth:
        raise ValueError(
            f"UINode tree exceeded maximum nesting depth ({_state.max_depth})"
        )
    if v is None:
        return None
    if isinstance(v, UINode):
        return v._to_dict_bounded(_depth + 1, _state)
    if isinstance(v, UIAction):
        return v.to_dict()
    if hasattr(v, "to_dict") and getattr(v, "__class__", None).__name__ == "UISignal":
        return v.to_dict()
    if isinstance(v, list):
        return [_serialize(item, _depth + 1, _state) for item in v]
    if isinstance(v, dict):
        return {k: _serialize(dv, _depth + 1, _state) for k, dv in v.items()}
    return v


@dataclass(slots=True)
class UINode:
    """Base class for all declarative UI components. Serializes to JSON."""
    type: str
    props: dict[str, Any] = field(default_factory=dict)

    def _to_dict_bounded(self, depth: int, state: _SerializeState | None) -> dict:
        if state is not None:
            if depth > state.max_depth:
                raise ValueError(
                    f"UINode tree exceeded maximum nesting depth ({state.max_depth})"
                )
            state.nodes += 1
            if state.nodes > state.max_nodes:
                raise ValueError(
                    f"UINode tree exceeded maximum node count ({state.max_nodes})"
                )
        return {
            "type": self.type,
            "props": {
                k: _serialize(v, depth + 1, state)
                for k, v in self.props.items()
                if v is not None
            },
        }

    def to_dict(
        self,
        *,
        max_depth: int = MAX_UI_DEPTH,
        max_nodes: int = MAX_UI_NODES,
        max_bytes: int = MAX_UI_BYTES,
    ) -> dict:
        """Serialize to JSON-compatible dict for wire transfer with safety bounds."""
        state = _SerializeState(max_depth=max_depth, max_nodes=max_nodes)
        result = self._to_dict_bounded(0, state)
        if max_bytes > 0:
            encoded = json.dumps(result, separators=(",", ":"), default=str).encode("utf-8")
            if len(encoded) > max_bytes:
                raise ValueError(
                    f"UINode payload too large: {len(encoded)} > {max_bytes} bytes"
                )
        return result


@dataclass(slots=True)
class UIAction:
    """Base class for UI actions (Call, Navigate, Send)."""
    action: str
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        result = {"action": self.action}
        result.update(self.params)
        return result
