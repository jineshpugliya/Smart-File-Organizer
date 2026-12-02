from __future__ import annotations

import os
import threading

import pytest

from core import config, fileops
from core.executor import Executor
from core.history import HistoryStore
from core.models import FileItem, PlanEntry
from core.planner import Planner
from core.settings import Settings
from core.utils import long_path


def build(tmp_path, files: dict[str, bytes], category=config.CAT_DOCUMENTS):
    src, dest = tmp_path / "src", tmp_path / "dest"
    entries = []
    for i, (rel, content) in enumerate(files.items()):
        p = src / rel
        os.makedirs(long_path(str(p.parent)), exist_ok=True)
        with open(long_path(str(p)), "wb") as fh:
            fh.write(content)
        st = os.stat(long_path(str(p)))
        rel_dir = os.path.dirname(rel)
        entries.append(PlanEntry(i, FileItem(str(p), rel_dir, p.name, p.suffix.lstrip("."),
                                             st.st_size, st.st_mtime_ns), category, category))
    Planner(str(dest), Settings()).resolve(entries)
    return src, dest, entries


def test_copy_never_overwrites(tmp_path):
    target = tmp_path / "t.txt"
    target.write_text("keep me")
    src = tmp_path / "s.txt"
    src.write_text("new")
    with pytest.raises(FileExistsError):
        fileops.copy_exclusive(str(src), str(target))
    with pytest.raises(FileExistsError):
        fileops.move_file(str(src), str(target))
    assert target.read_text() == "keep me" and src.exists()


def test_copy_run(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"aaa", os.path.join("x", "b.txt"): b"bb"})
    res = Executor(HistoryStore()).run(entries, "copy", str(src), str(dest))
    assert res.status == "completed" and res.done == 2 and not res.errors
    assert (dest / "Documents" / "a.txt").read_bytes() == b"aaa"
    assert (src / "a.txt").exists()
    assert (dest / config.DESTINATION_MARKER).exists()
    # timestamps preserved
    assert os.stat(dest / "Documents" / "a.txt").st_mtime_ns == entries[0].item.mtime_ns


def test_move_run(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"aaa"})
    res = Executor(HistoryStore()).run(entries, "move", str(src), str(dest))
    assert res.done == 1
    assert not (src / "a.txt").exists() and (dest / "Documents" / "a.txt").exists()


def test_collision_appearing_after_plan(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"new"})
    (dest / "Documents").mkdir(parents=True)
    (dest / "Documents" / "a.txt").write_bytes(b"appeared later")
    res = Executor(HistoryStore()).run(entries, "copy", str(src), str(dest))
    assert res.done == 1 and res.renamed_at_write == 1
    assert (dest / "Documents" / "a.txt").read_bytes() == b"appeared later"
    assert (dest / "Documents" / "a_1.txt").read_bytes() == b"new"


def test_changed_and_missing_files_are_skipped(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"aaa", "b.txt": b"bbb"})
    (src / "a.txt").write_bytes(b"changed content")
    (src / "b.txt").unlink()
    res = Executor(HistoryStore()).run(entries, "copy", str(src), str(dest))
    assert res.done == 0 and res.skipped == 2 and len(res.errors) == 2


def test_cancel_keeps_valid_history(tmp_path):
    files = {f"f{i}.txt": b"x" * 100 for i in range(20)}
    src, dest, entries = build(tmp_path, files)
    cancel = threading.Event()
    seen = []

    def progress(p):
        seen.append(p.files_done)
        if p.files_done >= 5:
            cancel.set()

    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest), cancel, progress)
    assert res.status == "cancelled"
    assert 5 <= res.done < 20
    run = hist.load_run(res.run_id)
    assert run.status == "cancelled" and len(run.entries) == res.done
    assert not list((dest / "Documents").glob("*.sfo-partial"))


def test_cancel_mid_large_file_removes_partial(tmp_path):
    src, dest, entries = build(tmp_path, {"big.bin": os.urandom(config.COPY_CHUNK_SIZE * 3)})
    cancel = threading.Event()
    orig = fileops.copy_exclusive

    def chunk_cancel(src_, dst_, cancel_=None, on_chunk=None, **kw):
        def cb(n):
            cancel.set()
            if on_chunk:
                on_chunk(n)
        return orig(src_, dst_, cancel_, cb, **kw)

    import core.executor as ex
    ex.copy_exclusive = chunk_cancel
    try:
        res = Executor(HistoryStore()).run(entries, "copy", str(src), str(dest), cancel)
    finally:
        ex.copy_exclusive = orig
    assert res.status == "cancelled" and res.done == 0
    assert not (dest / "Documents" / "big.bin").exists()
    assert not list((dest / "Documents").glob("*.sfo-partial"))
    # the cancelled operation is journaled as failed, so undo never treats it as pending
    hist = HistoryStore()
    assert hist.load_run(res.run_id).pending == []


@pytest.mark.skipif(os.name != "nt", reason="Windows file locking")
def test_locked_file_is_reported_not_fatal(tmp_path):
    import msvcrt
    src, dest, entries = build(tmp_path, {"locked.txt": b"x" * 10, "ok.txt": b"y"})
    fh = open(src / "locked.txt", "rb+")
    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 10)
    try:
        res = Executor(HistoryStore()).run(entries, "copy", str(src), str(dest))
    finally:
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 10)
        fh.close()
    assert res.done == 1 and len(res.errors) == 1
    assert not list((dest / "Documents").glob("*.sfo-partial"))


@pytest.mark.skipif(os.name != "nt", reason="long path prefix is Windows-specific")
def test_long_paths(tmp_path):
    deep = os.path.join(*["very_long_folder_name_" + str(i) for i in range(12)])
    src, dest, entries = build(tmp_path, {os.path.join(deep, "file.txt"): b"long"})
    assert len(entries[0].item.path) > 260
    s = Settings(preserve_structure=True)
    Planner(str(dest), s).resolve(entries)
    assert len(entries[0].dest_path) > 260
    res = Executor(HistoryStore()).run(entries, "move", str(src), str(dest))
    assert res.done == 1, res.errors
