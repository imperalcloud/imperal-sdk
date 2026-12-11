# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""One way to hand a user's file from anywhere to any extension.

A file a user owns has ONE handle: its ``document_id``. A file the user keeps in
the file manager also has a ``file_id`` (that app's record); the platform resolves
a ``file_id`` to its ``document_id``, so either names the file. A tool never carries the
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

# The keys a reference may name its file under, in the order the platform reads
# them: ``document_id`` (an int, the file itself) wins; else ``file_id`` (a
# string, the file manager's record -- a different key space, never an int
# document_id).
ID_KEYS = ("document_id", "file_id")
# The keys an inline file may carry its bytes under (first non-empty wins).
BYTE_KEYS = ("data_base64", "content", "data", "base64")
# Both spellings exist in the wild; a reference is emitted with both so a
# reader that looks for only one of them never falls back to "file" silently.
NAME_KEYS = ("name", "filename")
MIME_KEYS = ("mime_type", "content_type")
# Read (never written): a browser File object names its mime type ``type``.
_MIME_READ = MIME_KEYS + ("type",)

DEFAULT_MIME = "application/octet-stream"


class FileRefError(ValueError):
    """A value is not a usable file reference or inline file."""


def _first(item: Mapping[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        v = item.get(k)
        if v is not None and v != "":
            return v
    return None


def _doc_id(v: Any) -> Optional[int]:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def is_file_ref(item: Any) -> bool:
    """True for a mapping that names a file (a usable ``document_id``, else a
    non-empty ``file_id``) and carries no bytes of its own."""
    if not isinstance(item, Mapping):
        return False
    if any(item.get(k) for k in BYTE_KEYS):
        return False
    return _handle(item) is not None


def _handle(item: Mapping[str, Any]) -> Optional[tuple[Optional[int], str]]:
    """(document_id, file_id) a reference names, exactly one set; None if none.

    The first present id key wins. Under ``file_id`` the value is always a
    record id. Under ``document_id`` an int-like value is the file, a negative
    one names nothing, and other text (a record id written where a document_id
    belongs) is resolved as a file_id.
    """
    key = next((k for k in ID_KEYS if item.get(k) is not None and item.get(k) != ""), None)
    raw = item.get(key) if key else None
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (str, int)):
        return None
    if key == "file_id":              # a record id, even when it looks like a number
        text = str(raw).strip()
        return (None, text) if text else None
    did = _doc_id(raw)
    if did is not None:
        return did, ""
    text = str(raw).strip()
    if not text:
        return None
    try:
        int(text)
        return None                   # a negative number names nothing
    except ValueError:
        return None, text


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
    """A user's file by handle. Pass ``to_param()`` as a tool's file argument.

    Exactly one of ``document_id`` (the file) or ``file_id`` (the file
    manager's record, resolved by the platform) is set.
    """

    document_id: Optional[int] = None
    name: str = ""
    mime_type: str = ""
    size: Optional[int] = None
    sha256: str = ""
    file_id: str = ""

    def __post_init__(self) -> None:
        if self.document_id is not None:
            if isinstance(self.document_id, bool) or not isinstance(self.document_id, int):
                raise FileRefError(f"document_id must be an int, got {self.document_id!r}")
            if self.document_id < 0:
                raise FileRefError(f"document_id must be >= 0, got {self.document_id}")
            if self.file_id:
                raise FileRefError("give document_id or file_id, not both")
        elif not (isinstance(self.file_id, str) and self.file_id.strip()):
            raise FileRefError("a file reference needs a document_id or a file_id")
        if self.size is not None and self.size < 0:
            raise FileRefError(f"size must be >= 0, got {self.size}")

    @classmethod
    def from_param(cls, item: Any) -> "FileRef":
        """Parse a reference as a tool receives or a model writes it."""
        if not is_file_ref(item):
            raise FileRefError("not a file reference (needs document_id or file_id, and no bytes)")
        did, fid = _handle(item)
        return cls(
            document_id=did,
            file_id=fid,
            name=str(_first(item, NAME_KEYS) or ""),
            mime_type=str(_first(item, _MIME_READ) or ""),
            size=_int_or_none(_first(item, ("size", "size_bytes"))),
            sha256=str(_first(item, ("sha256", "content_hash")) or ""),
        )

    @classmethod
    def from_record(cls, rec: Mapping[str, Any]) -> "FileRef":
        """From what ``ctx.files.ingest`` / ``overview`` returns."""
        did = _doc_id(rec.get("document_id"))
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
        out: dict[str, Any] = ({"document_id": self.document_id} if self.document_id is not None
                               else {"file_id": self.file_id})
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
    url_mime = ""
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    else:
        s = str(raw)
        if s.startswith("data:") and "," in s:      # data URL: data:<mime>;base64,<data>
            head, s = s.split(",", 1)
            url_mime = head[5:].split(";", 1)[0]
        try:
            data = base64.b64decode("".join(s.split()), validate=True)   # line breaks allowed
        except (binascii.Error, ValueError) as e:
            raise FileRefError("file data is not valid base64") from e
    if max_bytes is not None and len(data) > max_bytes:
        raise FileRefError(f"file is {len(data)} bytes, over the {max_bytes} byte limit")
    return IncomingFile(
        name=str(_first(item, NAME_KEYS) or "file"),
        mime_type=str(_first(item, _MIME_READ) or url_mime or DEFAULT_MIME),
        data=data,
        document_id=_doc_id(item.get("document_id")),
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
    async def fetch_original(self, document_id: int) -> tuple[bytes, str, str]:
        """The file itself: (bytes, filename, mime_type)."""
        ...
