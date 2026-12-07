"""Paths relative to a root, safe on Windows: a path on another drive or UNC
share is not inside the root (``ntpath.relpath`` and ``ntpath.commonpath`` raise
``ValueError`` there; every caller wants "outside / not inside", never a crash).
"""
from __future__ import annotations

import os


def rel_within(path: str, root: str, *, pathmod=os.path) -> str | None:
    """Return ``path`` relative to ``root`` using ``/`` separators, or ``None``
    when ``path`` is not under ``root`` (different Windows drive/mount, UNC
    share, or escapes via ``..``).

    ``pathmod`` is injectable for cross-platform tests (pass ``ntpath`` on
    POSIX to exercise real Windows drive/UNC rules).
    """
    try:
        rel = pathmod.relpath(path, root)
    except ValueError:
        return None
    rel = rel.replace(pathmod.sep, "/")
    if getattr(pathmod, "altsep", None):
        rel = rel.replace(pathmod.altsep, "/")
    if rel == ".." or rel.startswith("../") or pathmod.isabs(rel):
        return None
    return rel


def is_within(path: str, root: str, *, pathmod=os.path) -> bool:
    """True iff ``path`` is inside (or equal to) ``root`` without crossing
    drives/mounts or escaping via ``..``. Never raises ``ValueError``."""
    return rel_within(path, root, pathmod=pathmod) is not None
