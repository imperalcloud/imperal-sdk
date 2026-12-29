# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Deterministic text & line-budget projection for zero-worker ``ViewSpec``.

Projects any ``ViewSpec`` + raw data rows into compact, bounded plain-text /
Markdown suitable for Webbee Terminal, Telegram, and compact panel previews,
without ever running a Python worker UI renderer.
"""
from __future__ import annotations

from typing import Any, Iterable, List, Optional, Union

from .spec import ViewSpec


class BudgetLines:
    """Line- and width-bounded text buffer for deterministic surface output."""

    __slots__ = ("max_lines", "max_width", "_lines", "_dropped")

    def __init__(self, max_lines: int = 40, max_width: int = 100) -> None:
        if max_lines < 1:
            raise ValueError("max_lines must be >= 1")
        if max_width < 16:
            raise ValueError("max_width must be >= 16")
        self.max_lines = max_lines
        self.max_width = max_width
        self._lines: List[str] = []
        self._dropped: int = 0

    def _clip(self, text: str) -> str:
        clean = text.replace("\r", " ").replace("\n", " ")
        if len(clean) <= self.max_width:
            return clean
        return clean[: self.max_width - 3].rstrip() + "..."

    def add(self, line: str) -> bool:
        """Append one line if within budget; returns False when truncated."""
        if len(self._lines) >= self.max_lines:
            self._dropped += 1
            return False
        self._lines.append(self._clip(line))
        return True

    def extend(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.add(line)

    @property
    def dropped(self) -> int:
        return self._dropped

    def render(self) -> str:
        if self._dropped == 0:
            return "\n".join(self._lines)
        # Reserve the final line for the truncation summary so total <= max_lines.
        if self.max_lines == 1:
            return self._clip(f"... (+{self._dropped + len(self._lines)} lines)")
        kept = self._lines[: self.max_lines - 1]
        extra = self._dropped + (len(self._lines) - len(kept))
        kept.append(self._clip(f"... (+{extra} more lines)"))
        return "\n".join(kept)


def _format_cell(val: Any) -> str:
    if val is None:
        return "-"
    if isinstance(val, bool):
        return "yes" if val else "no"
    return str(val)


def project_view_to_text(
    spec: Union[ViewSpec, dict],
    data: Any = None,
    *,
    max_lines: Optional[int] = None,
    max_width: int = 100,
) -> str:
    """Project a ``ViewSpec`` and optional live data into bounded text."""
    view = spec if isinstance(spec, ViewSpec) else ViewSpec.model_validate(spec)
    limit = max_lines or view.max_lines or 40
    buf = BudgetLines(max_lines=limit, max_width=max_width)

    header = f"# {view.title}"
    if view.subtitle:
        header += f" - {view.subtitle}"
    buf.add(header)

    rows: List[dict] = []
    if isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)]
    elif isinstance(data, dict) and isinstance(data.get("items"), list):
        rows = [r for r in data["items"] if isinstance(r, dict)]
    elif view.source and view.source.kind == "static" and isinstance(view.source.data, list):
        rows = [r for r in view.source.data if isinstance(r, dict)]

    if view.layout in ("table", "list") and view.columns:
        if not rows:
            buf.add(view.empty_state or "(empty)")
        else:
            buf.add(" | ".join(c.label for c in view.columns))
            buf.add("-+-".join("-" * min(len(c.label), 16) for c in view.columns))
            for row in rows:
                buf.add(" | ".join(_format_cell(row.get(c.key)) for c in view.columns))
    elif view.layout == "form" and view.fields:
        for f in view.fields:
            req = " *" if f.required else ""
            val = data.get(f.name, f.default) if isinstance(data, dict) else f.default
            buf.add(f"- {f.label}{req} [{f.kind}]: {_format_cell(val)}")
    elif view.layout == "detail" and isinstance(data, dict):
        for k, v in data.items():
            buf.add(f"- {k}: {_format_cell(v)}")
    elif view.layout == "markdown":
        text = data if isinstance(data, str) else (
            view.source.data if (view.source and isinstance(view.source.data, str)) else ""
        )
        if text:
            for line in text.splitlines():
                buf.add(line)
        else:
            buf.add(view.empty_state or "(empty)")
    elif view.blocks:
        for blk in view.blocks:
            buf.add(f"## {blk.title or blk.id} [{blk.kind}]")
            if blk.template:
                buf.add(blk.template)
            elif blk.columns:
                buf.add("Columns: " + ", ".join(c.label for c in blk.columns))
            elif blk.fields:
                buf.add("Fields: " + ", ".join(f.label for f in blk.fields))
    elif not rows:
        buf.add(view.empty_state or "(empty)")
    else:
        for row in rows:
            buf.add("- " + ", ".join(f"{k}={_format_cell(v)}" for k, v in row.items()))

    if view.actions:
        act_parts = []
        for a in view.actions:
            sc = f" [{a.shortcut}]" if a.shortcut else ""
            target = a.command or a.navigate or a.id
            act_parts.append(f"{a.label}{sc} -> {target}")
        buf.add("Actions: " + " | ".join(act_parts))

    return buf.render()
