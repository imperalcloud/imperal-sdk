"""Imperal SDK · Layout UI Components."""
from __future__ import annotations

from typing import Any, Literal
from .base import UIAction, UINode, validate_safe_classname


#: Accepted ``direction`` spellings for :func:`Stack`, mapped to what the
#: renderer actually understands. The long forms are not sugar we invented —
#: 20 live call sites across the shipped extensions already write them, and
#: they used to travel unnormalised and silently lay out the wrong way.
STACK_DIRECTIONS = {
    "v": "v", "vertical": "v", "column": "v", "col": "v",
    "h": "h", "horizontal": "h", "row": "h",
}


def Stack(
    children: list[UINode],
    direction: str = "v",
    gap: int = 3,
    wrap: bool | None = None,
    align: str = "",
    justify: str = "",
    sticky: bool = False,
    className: str = "",
) -> UINode:
    """Flex layout — vertical or horizontal.

    wrap: tri-state flex-wrap. ``None`` (default) → emit no prop, Panel applies
    direction-specific default (horizontal auto-wraps, vertical does not).
    ``True`` / ``False`` → explicit override, Panel respects as-is. Pass
    ``wrap=False`` on a horizontal Stack to opt out of auto-wrap.
    align/justify: flex alignment.
    sticky: pin to top of scroll container (useful for toolbars).
    className: custom CSS classes (overrides default system padding).
    """
    # Normalise the spelling instead of shipping it raw: "horizontal" used to
    # travel as-is and silently lay out vertically. A genuine typo now fails
    # HERE, loudly, rather than rendering the wrong way round with no clue why.
    key = direction.strip().lower() if isinstance(direction, str) else direction
    if key not in STACK_DIRECTIONS:
        raise ValueError(
            f"ui.Stack: unknown direction {direction!r}. "
            f"Use one of {', '.join(sorted(STACK_DIRECTIONS))}."
        )
    direction = STACK_DIRECTIONS[key]

    props: dict[str, Any] = {"children": children, "direction": direction, "gap": gap}
    if wrap is not None: props["wrap"] = wrap
    if align: props["align"] = align
    if justify: props["justify"] = justify
    if sticky: props["sticky"] = True
    if className:
        props["className"] = validate_safe_classname(className, field="ui.Stack.className")
    return UINode(type="Stack", props=props)


def Grid(children: list[UINode], columns: int = 2, gap: int = 3,
         className: str = "") -> UINode:
    """CSS Grid layout.

    columns: target column count. The renderer collapses toward one column on
    narrow viewports, so pick the widest sensible layout rather than a
    mobile-safe compromise.
    className: escape hatch for a one-off grid rule.
    """
    props: dict[str, Any] = {"children": children, "columns": columns, "gap": gap}
    if className:
        props["className"] = validate_safe_classname(className, field="ui.Grid.className")
    return UINode(type="Grid", props=props)


def Tabs(
    tabs: list[dict],
    default_tab: int | str = 0,
    *,
    active_tab: str | None = None,
    overflow: Literal["collapse", "scroll"] | None = None,
    trailing_action: UINode | None = None,
    on_change: UIAction | None = None,
) -> UINode:
    """Tabbed content. Each tab: {"id"?, "label", "badge"?, "dot_tone"?, "content"?, "children"?}."""
    props: dict[str, Any] = {"tabs": tabs, "default_tab": default_tab}
    if active_tab is not None:
        props["active_tab"] = active_tab
    if overflow is not None:
        if overflow not in ("collapse", "scroll"):
            raise ValueError(f"ui.Tabs: overflow must be 'collapse' or 'scroll', got {overflow!r}")
        props["overflow"] = overflow
    if trailing_action is not None:
        props["trailing_action"] = trailing_action
    if on_change is not None:
        props["on_change"] = on_change
    return UINode(type="Tabs", props=props)


def Page(children: list[UINode], title: str = "", subtitle: str = "") -> UINode:
    """Top-level page container."""
    props: dict[str, Any] = {"children": children}
    if title: props["title"] = title
    if subtitle: props["subtitle"] = subtitle
    return UINode(type="Page", props=props)


def Section(children: list[UINode], title: str = "", collapsible: bool = False) -> UINode:
    """Grouped section with optional title and collapsible behaviour."""
    props: dict[str, Any] = {"children": children, "collapsible": collapsible}
    if title: props["title"] = title
    return UINode(type="Section", props=props)


def Row(children: list[UINode], gap: int = 3) -> UINode:
    """Horizontal flex row — alias for Stack(direction='h')."""
    return UINode(type="Stack", props={"children": children, "direction": "h", "gap": gap})


def Column(children: list[UINode], gap: int = 3) -> UINode:
    """Vertical flex column — alias for Stack(direction='v')."""
    return UINode(type="Stack", props={"children": children, "direction": "v", "gap": gap})


def Accordion(sections: list[dict], allow_multiple: bool = False) -> UINode:
    """Collapsible accordion. Each section: {"id", "title", "children"}."""
    return UINode(type="Accordion", props={"sections": sections, "allow_multiple": allow_multiple})
