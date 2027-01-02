from __future__ import annotations

import re

from ..validator import ValidationIssue

RESERVED_NAMESPACES: frozenset[str] = frozenset({
    "core", "time", "people", "content", "comm", "media", "quantity",
    "money", "catalog", "task", "geo", "net", "metric", "event",
    "rating", "sec", "device",
})

_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+\Z")


class RoleError(ValueError):
    """Raised when a semantic role is malformed or uses a reserved namespace."""


def validate_custom_role(role: str) -> None:
    """Validate an extension-declared custom role."""
    if not _ROLE_RE.match(role):
        raise RoleError(
            f"Malformed role {role!r}: expected dotted lowercase, e.g. 'audio.bpm'."
        )
    ns = role.split(".", 1)[0]
    if ns in RESERVED_NAMESPACES:
        raise RoleError(
            f"Role {role!r} uses reserved namespace {ns!r}; "
            "custom roles must use a non-reserved namespace."
        )


def validate_custom_roles(rows: list[dict]) -> list[ValidationIssue]:
    """Validate inline IR custom_roles against the reserved-namespace rule. Aggregates."""
    issues: list[ValidationIssue] = []
    for row in rows:
        role = row.get("role", "")
        try:
            validate_custom_role(role)
        except RoleError as exc:
            issues.append(ValidationIssue(rule="IR-ROLE", level="ERROR", message=str(exc)))
    return issues
