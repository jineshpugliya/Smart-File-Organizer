from __future__ import annotations

import ctypes
import os
import sys

import pytest

from core import config
from core.scanner import Scanner, validate_folders
from core.settings import IgnoreList, Settings


def build_tree(root):
    (root / "sub" / "deep").mkdir(parents=True)
    (root / "a.txt").write_text("a")
    (root / "sub" / "b.jpg").write_bytes(b"b")
    (root / "sub" / "deep" / "c.mp4").write_bytes(b"c")
    (root / "Thumbs.db").write_bytes(b"x")
    (root / "~$draft.docx").write_bytes(b"x")
    (root / "temp.tmp").write_bytes(b"x")
    (root / "$RECYCLE.BIN").mkdir()
    (root / "$RECYCLE.BIN" / "junk.txt").write_text("x")


def names(result):
    return sorted(i.name for i in result.items)


def test_scan_recursive_and_skip_rules(tmp_path):
    src = tmp_path / "src"
    build_tree(src)
    res = Scanner(Settings()).scan(str(src), str(tmp_path / "dest"))
    assert names(res) == ["a.txt", "b.jpg", "c.mp4"]
    assert res.skipped["system / temporary"] == 3
    assert res.skipped["system folder"] == 1
    deep = next(i for i in res.items if i.name == "c.mp4")
    assert deep.rel_dir == os.path.join("sub", "deep")


def test_scan_non_recursive(tmp_path):
    src = tmp_path / "src"
    build_tree(src)
    res = Scanner(Settings(include_subfolders=False)).scan(str(src), "")
    assert names(res) == ["a.txt"]


def test_ignore_list(tmp_path):
    src = tmp_path / "src"
    build_tree(src)
    s = Settings(ignore=IgnoreList(extensions=["txt"], folders=["deep"], patterns=[]))
    res = Scanner(s).scan(str(src), "")
    assert names(res) == ["b.jpg"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows attributes")
def test_hidden_files_skipped(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    h = src / "secret.txt"
    h.write_text("x")
    ctypes.windll.kernel32.SetFileAttributesW(str(h), config.FILE_ATTRIBUTE_HIDDEN)
    (src / "visible.txt").write_text("x")
    assert names(Scanner(Settings()).scan(str(src), "")) == ["visible.txt"]
    assert names(Scanner(Settings(skip_hidden=False)).scan(str(src), "")) == \
        ["secret.txt", "visible.txt"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_junctions_not_followed(tmp_path):
    import _winapi
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.txt").write_text("x")
    src = tmp_path / "src"
    src.mkdir()
    (src / "ok.txt").write_text("x")
    _winapi.CreateJunction(str(outside), str(src / "link"))
    res = Scanner(Settings()).scan(str(src), "")
    assert names(res) == ["ok.txt"]
    assert res.skipped["link / junction"] == 1


def test_destination_inside_source_is_skipped_and_invalid(tmp_path):
    src = tmp_path / "src"
    build_tree(src)
    dest = src / "organized"
    dest.mkdir()
    (dest / "x.txt").write_text("x")
    v = validate_folders(str(src), str(dest))
    assert not v.ok and "inside the source" in v.errors[0]
    res = Scanner(Settings()).scan(str(src), str(dest))
    assert "x.txt" not in names(res)


def test_validation(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    src.mkdir()
    dest.mkdir()
    assert validate_folders(str(src), str(dest)).ok
    before = set(os.listdir(dest))
    validate_folders(str(src), str(dest), "move")           # live validation: read-only
    assert set(os.listdir(dest)) == before and not any(
        n.startswith(".sfo-write-test") for n in os.listdir(src))
    assert validate_folders(str(src), str(dest), "move", probe_write=True).ok
    assert not validate_folders(str(src), str(src)).ok
    assert not validate_folders("", str(dest)).ok
    assert not validate_folders(str(tmp_path / "missing"), str(dest)).ok
    # destination that does not exist yet but whose parent does -> warning only
    v = validate_folders(str(src), str(tmp_path / "new_dest"))
    assert v.ok and v.warnings
    # source inside a managed destination (marker file) -> blocked
    (dest / config.DESTINATION_MARKER).write_text("x")
    inner = dest / "Documents"
    inner.mkdir()
    assert not validate_folders(str(inner), str(tmp_path / "other")).ok
