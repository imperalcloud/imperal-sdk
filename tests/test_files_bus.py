# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""imperal_sdk.files: one reference shape for a user's file across extensions."""
import base64

import pytest

from imperal_sdk.context import Context
from imperal_sdk.files import (
    FileRef, FileRefError, FilesProtocol, IncomingFile,
    count_file_refs, is_file_ref, iter_file_refs, read_file_param,
)
from imperal_sdk.testing import MockContext, MockFiles


# ── the reference ───────────────────────────────────────────────────────────

def test_document_id_zero_is_a_reference():
    assert is_file_ref({"document_id": 0})


@pytest.mark.parametrize("item", [
    {"document_id": 7, "data_base64": "aGk="},   # inline file, leave alone
    {"document_id": ""}, {"file_id": None}, {"file_id": True}, {"document_id": " "},
    {"document_id": True}, {"document_id": -1}, {}, "7", 7, None, [{"document_id": 1}],
])
def test_not_a_reference(item):
    assert not is_file_ref(item)


def test_string_document_id_is_read_as_int():
    assert FileRef.from_param({"document_id": "12"}).document_id == 12


def test_file_id_is_its_own_key_space():
    # a file manager record id is never read as a document_id, numeric or not
    for fid in ("12", "5f1c-uuid"):
        ref = FileRef.from_param({"file_id": fid, "name": "a.txt"})
        assert ref.document_id is None and ref.file_id == fid
        assert ref.to_param() == {"file_id": fid, "name": "a.txt", "filename": "a.txt"}
    assert is_file_ref({"file_id": "abc"})
    assert not is_file_ref({"file_id": "  "})


def test_document_id_wins_over_file_id():
    ref = FileRef.from_param({"document_id": 4, "file_id": "abc"})
    assert (ref.document_id, ref.file_id) == (4, "")


def test_text_written_as_document_id_is_resolved_as_file_id():
    # the platform resolves a record id put under document_id; so does the SDK
    ref = FileRef.from_param({"document_id": "5f1c-uuid"})
    assert (ref.document_id, ref.file_id) == (None, "5f1c-uuid")
    assert not is_file_ref({"document_id": "-3"})


@pytest.mark.parametrize("kw", [{}, {"file_id": ""}, {"document_id": 1, "file_id": "a"}])
def test_exactly_one_handle(kw):
    with pytest.raises(FileRefError):
        FileRef(**kw)


def test_round_trip_emits_both_spellings():
    ref = FileRef(document_id=5, name="a.pdf", mime_type="application/pdf", size=10, sha256="ab")
    p = ref.to_param()
    assert p == {"document_id": 5, "name": "a.pdf", "filename": "a.pdf",
                 "mime_type": "application/pdf", "content_type": "application/pdf",
                 "size": 10, "sha256": "ab"}
    assert FileRef.from_param(p) == ref


def test_minimal_param_has_no_empty_keys():
    assert FileRef(document_id=3).to_param() == {"document_id": 3}


def test_from_param_reads_other_spellings():
    ref = FileRef.from_param({"document_id": 1, "filename": "x.png",
                              "content_type": "image/png", "size_bytes": "4", "content_hash": "h"})
    assert (ref.name, ref.mime_type, ref.size, ref.sha256) == ("x.png", "image/png", 4, "h")


@pytest.mark.parametrize("kw", [{"document_id": -1}, {"document_id": "1"},
                                {"document_id": True}, {"document_id": 1, "size": -2}])
def test_invalid_ref_refused(kw):
    with pytest.raises(FileRefError):
        FileRef(**kw)


def test_from_param_refuses_inline_file():
    with pytest.raises(FileRefError):
        FileRef.from_param({"document_id": 1, "data_base64": "aGk="})


def test_from_record_needs_an_id():
    with pytest.raises(FileRefError):
        FileRef.from_record({"filename": "x"})


def test_iter_and_count_refs_in_call_params():
    params = {"file": {"document_id": 1}, "files": [{"document_id": 2}, {"x": 1}, {"file_id": "3"}],
              "title": "t", "inline": {"document_id": 4, "data_base64": "aGk="}}
    assert [r.get("document_id", r.get("file_id")) for r in iter_file_refs(params)] == [1, 2, "3"]
    assert count_file_refs(params) == 3
    assert count_file_refs(None) == 0


# ── the received file ───────────────────────────────────────────────────────

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def test_read_inline_file():
    f = read_file_param({"document_id": 9, "filename": "r.txt", "content_type": "text/plain",
                         "data_base64": _b64(b"hello")})
    assert f == IncomingFile(name="r.txt", mime_type="text/plain", data=b"hello", document_id=9)
    assert f.size == 5


def test_read_defaults_and_data_url():
    f = read_file_param({"content": "data:text/plain;base64," + _b64(b"x")})
    assert (f.name, f.mime_type, f.data) == ("file", "text/plain", b"x")
    assert read_file_param({"content": _b64(b"x")}).mime_type == "application/octet-stream"


def test_read_mime_from_data_url_and_type_key_and_wrapped_base64():
    f = read_file_param({"data_base64": "data:image/png;base64," + _b64(b"png")})
    assert f.mime_type == "image/png"
    assert read_file_param({"type": "text/csv", "data": _b64(b"a,b")}).mime_type == "text/csv"
    wrapped = _b64(b"x" * 90)
    assert read_file_param({"data_base64": wrapped[:60] + "\n" + wrapped[60:]}).data == b"x" * 90


def test_unresolved_reference_is_refused_not_empty():
    with pytest.raises(FileRefError, match="not resolved"):
        read_file_param({"document_id": 9})


@pytest.mark.parametrize("item,msg", [
    ({"name": "x"}, "no data"), ({"data_base64": "!!!"}, "base64"), ("x", "object"),
])
def test_read_bad_file(item, msg):
    with pytest.raises(FileRefError, match=msg):
        read_file_param(item)


def test_read_size_limit():
    with pytest.raises(FileRefError, match="limit"):
        read_file_param({"data_base64": _b64(b"12345")}, max_bytes=4)
    assert read_file_param({"data_base64": _b64(b"1234")}, max_bytes=4).size == 4


# ── ctx.files ───────────────────────────────────────────────────────────────

def test_context_has_files_slot_and_mock_fits_protocol():
    ctx = MockContext()
    assert isinstance(ctx.files, MockFiles)
    assert isinstance(ctx.files, FilesProtocol)
    assert "files" in Context.__dataclass_fields__


@pytest.mark.asyncio
async def test_mock_files_hand_over_between_extensions():
    ctx = MockContext()
    rec = await ctx.files.ingest(b"%PDF-1", "report.pdf", "application/pdf")
    again = await ctx.files.ingest(b"%PDF-1", "copy.pdf")
    assert again["document_id"] == rec["document_id"] and again["status"] == "cached"

    param = FileRef.from_record(rec).to_param()
    assert is_file_ref(param) and param["filename"] == "report.pdf"

    ov = await ctx.files.overview(param["document_id"])
    assert ov["size"] == 6
    assert (await ctx.files.read(param["document_id"], limit=3))["text"] == "%PD"
    assert await ctx.files.fetch_original(param["document_id"]) == (
        b"%PDF-1", "report.pdf", "application/pdf")
    assert await ctx.files.delete(param["document_id"]) is True
    assert await ctx.files.delete(param["document_id"]) is False
    with pytest.raises(FileNotFoundError):
        await ctx.files.overview(param["document_id"])


def test_as_user_does_not_carry_files_over():
    from imperal_sdk.types.identity import UserContext
    ctx = Context(user=UserContext(imperal_id="__system__", email="", tenant_id="t", role="system",
                                   scopes=["*"]), files=MockFiles())
    assert ctx.as_user("u1").files is None
