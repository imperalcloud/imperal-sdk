"""Cross-platform tests for imperal_sdk.paths (Windows drive/UNC safety)."""
from __future__ import annotations

import ntpath
import posixpath

from imperal_sdk.paths import is_within, rel_within


def test_different_windows_drive_returns_none_not_value_error():
    assert rel_within(r"D:\data\a.py", r"C:\repo", pathmod=ntpath) is None
    assert not is_within(r"D:\data\a.py", r"C:\repo", pathmod=ntpath)


def test_unc_share_vs_drive_returns_none_not_value_error():
    assert rel_within(r"\\srv\share\a.py", r"C:\repo", pathmod=ntpath) is None
    assert not is_within(r"\\srv\share\a.py", r"C:\repo", pathmod=ntpath)
    assert rel_within(r"C:\repo\a.py", r"\\srv\share", pathmod=ntpath) is None


def test_extended_length_vs_regular_drive_returns_none():
    assert rel_within(r"\\?\D:\other\a.py", r"C:\repo", pathmod=ntpath) is None


def test_inside_windows_path_returns_slash_relative():
    assert rel_within(r"C:\repo\src\a.py", r"C:\repo", pathmod=ntpath) == "src/a.py"
    assert rel_within(r"C:\repo", r"C:\repo", pathmod=ntpath) == "."
    assert is_within(r"C:\repo\src\a.py", r"C:\repo", pathmod=ntpath)
    assert is_within(r"C:\repo", r"C:\repo", pathmod=ntpath)


def test_windows_outside_via_dotdot_returns_none():
    assert rel_within(r"C:\other\a.py", r"C:\repo", pathmod=ntpath) is None
    assert rel_within(r"C:\repo_sibling\a.py", r"C:\repo", pathmod=ntpath) is None
    assert not is_within(r"C:\other\a.py", r"C:\repo", pathmod=ntpath)


def test_posix_inside_and_outside():
    assert rel_within("/repo/src/a.py", "/repo", pathmod=posixpath) == "src/a.py"
    assert rel_within("/repo", "/repo", pathmod=posixpath) == "."
    assert rel_within("/other/a.py", "/repo", pathmod=posixpath) is None
    assert rel_within("/repo2/a.py", "/repo", pathmod=posixpath) is None
    assert is_within("/repo/a.py", "/repo", pathmod=posixpath)
    assert not is_within("/other/a.py", "/repo", pathmod=posixpath)
