# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""One way to hand a user's file from anywhere to any extension.

A file a user owns has ONE handle: its ``document_id``. A tool never carries the
file's bytes through a conversation; it carries a :class:`FileRef`. When that
reference is passed as a tool argument, the platform turns it back into the file
before the receiving handler runs, so the handler gets an inline file
(``data_base64`` + name + mime type) it can read with :func:`read_file_param`.

    # extension A makes a file and hands it on
    ref = await ctx.files.ingest(pdf_bytes, "report.pdf", "application/pdf")
    return ActionResult.success({"file": FileRef.from_record(ref).to_param()})

    # extension B (any app, e.g. a site's media library) receives it
    @ext.tool("upload_media")
    async def upload_media(ctx, file: dict):
        f = read_file_param(file)          # IncomingFile(name, mime_type, data)

This module is the single definition of the reference's shape. It is pure: no
network, no state.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Protocol, runtime_checkable

__all__ = [
    "ID_KEYS", "BYTE_KEYS", "NAME_KEYS", "MIME_KEYS",
    "FileRef", "IncomingFile", "FileRefError", "FilesProtocol",
    "is_file_ref", "iter_file_refs", "count_file_refs", "read_file_param",
]

# The keys a reference may name its document under (first wins).
ID_KEYS = ("document_id", "file_id")
# The keys an inline file may carry its bytes under (first non-empty wins).
BYTE_KEYS = ("data_base64", "content", "data", "base64")
# Both spellings exist in the wild; a reference is emitted with both so a
# reader that looks for only one of them never falls back to "file" silently.
NAME_KEYS = ("name", "filename")
MIME_KEYS = ("mime_type", "content_type")

DEFAULT_MIME = "application/octet-stream"


class FileRefError(ValueError):
    """A value is not a usable file reference or inline file."""


def _first(item: Mapping[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        v = item.get(k)
        if v is not None and v != "":
            return v
    return None


def _id_raw(item: Mapping[str, Any]) -> Any:
    # An ABSENT test, not a truthy one: document_id 0 is a real id.
    return _first(item, ID_KEYS)


def is_file_ref(item: Any) -> bool:
    """True for a mapping that names a document and carries no bytes of its own."""
    if not isinstance(item, Mapping):
        return False
    if any(item.get(k) for k in BYTE_KEYS):
        return False
    raw = _id_raw(item)
    if raw is None or isinstance(raw, bool):
        return False
    try:
        return int(raw) >= 0
    except (TypeError, ValueError):
        return False


def iter_file_refs(params: Mapping[str, Any] | None):
    """Every reference among a call's top-level arguments and their lists."""
    for value in (params or {}).values():
        if is_file_ref(value):
            yield value
        elif isinstance(value, (list, tuple)):
            for it in value:
                if is_file_ref(it):
                    yield it


def count_file_refs(params: Mapping[str, Any] | None) -> int:
    return sum(1 for _ in iter_file_refs(params))


def _int_or_none(v: Any) -> Optional[int]:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class FileRef:
    """A user's file by handle. Pass ``to_param()`` as a tool's file argument."""

    document_id: int
    name: str = ""
    mime_type: str = ""
    size: Optional[int] = None
    sha256: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.document_id, bool) or not isinstance(self.document_id, int):
            raise FileRefError(f"document_id must be an int, got {self.document_id!r}")
        if self.document_id < 0:
            raise FileRefError(f"document_id must be >= 0, got {self.document_id}")
        if self.size is not None and self.size < 0:
            raise FileRefError(f"size must be >= 0, got {self.size}")

    @classmethod
    def from_param(cls, item: Any) -> "FileRef":
        """Parse a reference as a tool receives or a model writes it."""
        if not is_file_ref(item):
            raise FileRefError("not a file reference (needs document_id and no bytes)")
        return cls(
            document_id=int(_id_raw(item)),
            name=str(_first(item, NAME_KEYS) or ""),
            mime_type=str(_first(item, MIME_KEYS) or ""),
            size=_int_or_none(_first(item, ("size", "size_bytes"))),
            sha256=str(_first(item, ("sha256", "content_hash")) or ""),
        )

    @classmethod
    def from_record(cls, rec: Mapping[str, Any]) -> "FileRef":
        """From what ``ctx.files.ingest`` / ``overview`` returns."""
        did = _int_or_none(_first(rec, ID_KEYS))
        if did is None:
            raise FileRefError("record has no document_id")
        return cls(
            document_id=did,
            name=str(_first(rec, ("filename", "name", "original_filename")) or ""),
            mime_type=str(_first(rec, MIME_KEYS) or ""),
            size=_int_or_none(_first(rec, ("size", "size_bytes", "file_size"))),
            sha256=str(_first(rec, ("sha256", "content_hash")) or ""),
        )

    def to_param(self) -> dict:
        """The wire form: both name and both mime spellings, no bytes."""
        out: dict[str, Any] = {"document_id": self.document_id}
        if self.name:
            out["name"] = out["filename"] = self.name
        if self.mime_type:
            out["mime_type"] = out["content_type"] = self.mime_type
        if self.size is not None:
            out["size"] = self.size
        if self.sha256:
            out["sha256"] = self.sha256
        return out


@dataclass(frozen=True)
class IncomingFile:
    """A file as a handler receives it: name, mime type and the bytes."""

    name: str
    mime_type: str
    data: bytes
    document_id: Optional[int] = None

    @property
    def size(self) -> int:
        return len(self.data)


def read_file_param(item: Any, *, max_bytes: Optional[int] = None) -> IncomingFile:
    """An inline file argument -> :class:`IncomingFile`.

    Raises :class:`FileRefError` when the argument is still a bare reference
    (the platform did not resolve it: the handler must not create an empty
    file), carries no bytes, carries bytes that are not base64, or is over
    ``max_bytes``.
    """
    if not isinstance(item, Mapping):
        raise FileRefError("file argument must be an object")
    raw = _first(item, BYTE_KEYS)
    if raw is None:
        if is_file_ref(item):
            raise FileRefError("file reference was not resolved to a file")
        raise FileRefError("file argument carries no data")
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    else:
        s = str(raw)
        if s.startswith("data:") and "," in s:      # data URL
            s = s.split(",", 1)[1]
        try:
            data = base64.b64decode(s, validate=True)
        except (binascii.Error, ValueError) as e:
            raise FileRefError("file data is not valid base64") from e
    if max_bytes is not None and len(data) > max_bytes:
        raise FileRefError(f"file is {len(data)} bytes, over the {max_bytes} byte limit")
    return IncomingFile(
        name=str(_first(item, NAME_KEYS) or "file"),
        mime_type=str(_first(item, MIME_KEYS) or DEFAULT_MIME),
        data=data,
        document_id=_int_or_none(_id_raw(item)),
    )


@runtime_checkable
class FilesProtocol(Protocol):
    """``ctx.files``: the user's files, scoped to the user the call acts for."""

    async def ingest(self, content: bytes, filename: str, mime_type: str | None = None) -> dict: ...
    async def read(self, document_id: int, offset: int = 0, limit: int = 40_000) -> dict: ...
    async def search(self, query: str, k: int = 6) -> list[dict]: ...
    async def overview(self, document_id: int) -> dict: ...
    async def extract(self, content: bytes, filename: str, view: str = "clean") -> dict: ...
    async def delete(self, document_id: int) -> bool: ...
