from __future__ import annotations

import json
import os

from core import config
from core.executor import Executor
from core.history import HistoryStore
from core.utils import long_path
from tests.test_executor import build


def snapshot(root) -> dict[str, bytes]:
    out = {}
    for dirpath, _, files in os.walk(long_path(str(root))):
        for f in files:
            p = os.path.join(dirpath, f)
            out[os.path.relpath(p, long_path(str(root)))] = open(p, "rb").read()
    return out


FILES = {"a.txt": b"aaa", os.path.join("x", "b.txt"): b"bb", os.path.join("x", "y", "c.txt"): b"c"}


def test_copy_undo_roundtrip(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    before_src = snapshot(src)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    run = hist.load_run(res.run_id)
    assert hist.latest_undoable().run_id == run.run_id
    u = hist.undo(run)
    assert u.restored == 3 and u.failed == 0
    assert snapshot(src) == before_src
    assert not dest.exists()                      # created by the run, now removed
    assert hist.list_runs()[0].status == "undone"
    assert hist.latest_undoable() is None


def test_move_undo_roundtrip(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    before = snapshot(src)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    assert snapshot(src) == {}
    u = hist.undo(hist.load_run(res.run_id))
    assert u.restored == 3 and u.failed == 0
    assert snapshot(src) == before
    assert not dest.exists()


def test_move_undo_recreates_folders_and_handles_occupied_original(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    # user removed an emptied source folder and created a new file at an original path
    os.rmdir(src / "x" / "y")
    (src / "a.txt").write_bytes(b"new file")
    u = hist.undo(hist.load_run(res.run_id))
    assert u.restored == 3 and u.renamed == 1
    assert (src / "a.txt").read_bytes() == b"new file"
    assert (src / "a_1.txt").read_bytes() == b"aaa"
    assert (src / "x" / "y" / "c.txt").read_bytes() == b"c"


def test_copy_undo_keeps_modified_files_unless_forced(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    edited = dest / "Documents" / "a.txt"
    edited.write_bytes(b"edited by user after the run")
    run = hist.load_run(res.run_id)
    modified = hist.find_modified_copies(run)
    assert [m.new_path for m in modified] == [str(edited)]
    u = hist.undo(run, delete_modified=False)
    assert u.restored == 2 and u.skipped == 1
    assert edited.exists()


def test_copy_undo_delete_anyway(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    (dest / "Documents" / "a.txt").write_bytes(b"edited")
    u = hist.undo(hist.load_run(res.run_id), delete_modified=True)
    assert u.restored == 3 and not dest.exists()


def test_undo_does_not_remove_preexisting_folders(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    (dest / "Documents").mkdir(parents=True)
    (dest / "Documents" / "mine.txt").write_text("user file")
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    hist.undo(hist.load_run(res.run_id))
    assert (dest / "Documents" / "mine.txt").read_text() == "user file"
    assert sorted(os.listdir(dest / "Documents")) == ["mine.txt"]
    # the marker this run added is gone even though a category folder remains
    assert sorted(os.listdir(dest)) == ["Documents"]


def test_marker_kept_while_run_files_remain(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    (dest / "Documents" / "a.txt").write_bytes(b"edited by user after the run")
    hist.undo(hist.load_run(res.run_id), delete_modified=False)
    assert (dest / "Documents" / "a.txt").exists()
    assert (dest / config.DESTINATION_MARKER).exists()


def test_interrupted_run_is_recoverable(tmp_path):
    """Simulate a crash: journal has begin lines whose done lines were never written."""
    src, dest, entries = build(tmp_path, FILES)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    jpath = hist.journal_path(res.run_id)
    lines = jpath.read_text(encoding="utf-8").splitlines()
    kept = [ln for ln in lines if json.loads(ln)["t"] != "done" or json.loads(ln)["i"] == 0]
    jpath.write_text("\n".join(kept) + "\n{\"t\": \"do", encoding="utf-8")  # torn line
    run = hist.load_run(res.run_id)
    run.status = "in_progress"
    hist.update_meta(run)
    meta = json.loads(hist.index_path.read_text(encoding="utf-8"))
    for m in meta["runs"]:
        m["file_count"], m["total_bytes"] = 0, 0          # as a crashed run leaves them
    hist.index_path.write_text(json.dumps(meta), encoding="utf-8")
    assert hist.recover_interrupted() == 1
    run = hist.load_run(res.run_id)
    assert run.status == "interrupted" and len(run.entries) == 1 and len(run.pending) == 2
    assert run.file_count == 1 and run.total_bytes == 3     # rebuilt from the journal
    u = hist.undo(run)
    assert u.restored == 3 and u.failed == 0
    assert (src / "x" / "y" / "c.txt").exists()


def test_history_prune_and_latest(tmp_path):
    hist = HistoryStore()
    ids = []
    for i in range(5):
        src, dest, entries = build(tmp_path / f"r{i}", {"a.txt": b"a"})
        ids.append(Executor(hist, history_limit=3).run(entries, "copy", str(src),
                                                       str(dest)).run_id)
    runs = hist.list_runs()
    assert [r.run_id for r in runs] == list(reversed(ids[-3:]))
    assert not hist.journal_path(ids[0]).exists()
    assert hist.latest_undoable().run_id == ids[-1]


def test_marker_removed_from_preexisting_destination(tmp_path):
    src, dest, entries = build(tmp_path, FILES)
    dest.mkdir()
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    assert (dest / config.DESTINATION_MARKER).exists()
    hist.undo(hist.load_run(res.run_id))
    assert dest.exists() and os.listdir(dest) == []
