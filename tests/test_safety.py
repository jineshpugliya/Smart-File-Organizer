"""Regression tests for data-safety edge cases found in review."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core import config
from core.executor import Executor
from core.history import HistoryStore
from core.models import RunEntry
from core.planner import Planner
from core.settings import Settings, SettingsStore
from core.utils import long_path
from tests.test_executor import build
from tests.test_planner import make_entry


def _fake_run(hist: HistoryStore, mode: str, src: Path, dest: Path, begins, status: str):
    """A run whose journal holds only ``begin`` lines (what a crash leaves)."""
    run, journal = hist.new_run(mode, str(src), str(dest))
    for i, rec in enumerate(begins):
        journal.begin(i, rec)
    journal.close()
    run.status = status
    hist.update_meta(run)
    return hist.load_run(run.run_id)


def test_unconfirmed_begin_is_ignored_unless_run_crashed(tmp_path):
    """A failed operation must never let undo delete a file the user put there later."""
    src, dest = tmp_path / "src", tmp_path / "dest" / "Documents"
    src.mkdir()
    dest.mkdir(parents=True)
    (src / "a.txt").write_bytes(b"12345")
    users = dest / "a.txt"
    users.write_bytes(b"ABCDE")                     # same size, the user's own file
    rec = RunEntry(str(src / "a.txt"), str(users), "copy", 5, "Documents")
    hist = HistoryStore()
    run = _fake_run(hist, "copy", src, dest.parent, [rec], "completed")
    hist.undo(run)
    assert users.read_bytes() == b"ABCDE"


def test_interrupted_copy_only_deletes_identical_file(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest" / "Documents"
    src.mkdir()
    dest.mkdir(parents=True)
    (src / "same.txt").write_bytes(b"12345")
    (src / "diff.txt").write_bytes(b"12345")
    (dest / "same.txt").write_bytes(b"12345")        # our finished copy
    (dest / "diff.txt").write_bytes(b"XXXXX")        # same size, different content
    recs = [RunEntry(str(src / n), str(dest / n), "copy", 5, "Documents")
            for n in ("same.txt", "diff.txt")]
    hist = HistoryStore()
    run = _fake_run(hist, "copy", src, dest.parent, recs, "interrupted")
    hist.undo(run)
    assert not (dest / "same.txt").exists()
    assert (dest / "diff.txt").read_bytes() == b"XXXXX"


def test_crash_between_cross_volume_copy_and_delete(tmp_path):
    """Both the original and the complete copy exist: undo removes only the copy."""
    src, dest = tmp_path / "src", tmp_path / "dest" / "Videos"
    src.mkdir()
    dest.mkdir(parents=True)
    (src / "clip.mp4").write_bytes(b"video" * 100)
    (dest / "clip.mp4").write_bytes(b"video" * 100)
    rec = RunEntry(str(src / "clip.mp4"), str(dest / "clip.mp4"), "move", 500, "Videos")
    hist = HistoryStore()
    run = _fake_run(hist, "move", src, dest.parent, [rec], "interrupted")
    u = hist.undo(run)
    assert (src / "clip.mp4").read_bytes() == b"video" * 100
    assert not (dest / "clip.mp4").exists() and u.failed == 0


def test_copy_replaced_by_user_file_is_not_deleted(tmp_path):
    """Same size + mtime is not enough: the file ID must still be the copy's."""
    src, dest, entries = build(tmp_path, {"a.txt": b"aaa", "b.txt": b"bbb"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    copy_b = dest / "Documents" / "b.txt"
    copy_b.unlink()
    os.rename(src / "b.txt", copy_b)                # the user's original now lives there
    run = hist.load_run(res.run_id)
    flagged = {Path(e.new_path).name: hist.copy_concern(e)
               for e in hist.find_modified_copies(run)}
    assert set(flagged) == {"b.txt"}
    u = hist.undo(run, delete_modified=False)
    assert copy_b.read_bytes() == b"bbb" and u.restored == 1 and u.skipped == 1


def test_copy_whose_original_was_deleted_needs_confirmation(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"aaa"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    (src / "a.txt").unlink()
    run = hist.load_run(res.run_id)
    assert hist.copy_concern(run.entries[0]) == "its original no longer exists"
    hist.undo(run)
    assert (dest / "Documents" / "a.txt").read_bytes() == b"aaa"


def test_no_false_duplicate_between_64_and_128_kb(tmp_path):
    head = b"h" * config.QUICK_HASH_BYTES
    dest = tmp_path / "dest"
    (dest / "Documents").mkdir(parents=True)
    (dest / "Documents" / "old.bin").write_bytes(head + b"A" * 30_000)
    a = make_entry(tmp_path, 1, "new.bin", content=head + b"B" * 30_000, rel_dir="x")
    b = make_entry(tmp_path, 2, "other.bin", content=head + b"C" * 30_000, rel_dir="y")
    stats = Planner(str(dest), Settings(skip_duplicates=True)).resolve([a, b])
    assert stats.duplicates == 0 and a.duplicate_of is None and b.duplicate_of is None


def test_old_utf8_journal_with_torn_multibyte_line(tmp_path):
    src, dest, entries = build(tmp_path, {"résumé.txt": b"r"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    jpath = hist.journal_path(res.run_id)
    lines = [json.loads(ln) for ln in jpath.read_text(encoding="utf-8").splitlines()]
    raw = "\n".join(json.dumps(r, ensure_ascii=False) for r in lines if r["t"] != "done")
    torn = json.dumps({"t": "done", "i": 0, "x": "写真写真"}, ensure_ascii=False).encode()
    jpath.write_bytes(raw.encode("utf-8") + b"\n" + torn[: torn.index("写".encode()) + 1])
    run = hist.load_run(res.run_id)
    run.status = "interrupted"
    assert len(run.pending) == 1
    assert hist.undo(run).restored == 1 and (src / "résumé.txt").exists()


@pytest.mark.skipif(os.name != "nt", reason="NTFS name rules")
def test_unusual_names_are_organised(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    lone = "bad\udc80name.txt"                      # unpaired surrogate: legal on NTFS
    for name, data in ((lone, b"1"), ("notes.txt", b"plain"), ("notes.txt ", b"space")):
        with open(long_path(str(src / name)), "wb") as fh:
            fh.write(data)
    from core.scanner import Scanner
    from core.session import ReviewSession  # noqa: F401 - import check only
    items = Scanner(Settings()).scan(str(src), str(tmp_path / "dest")).items
    names = sorted(i.name for i in items)
    assert names == sorted([lone, "notes.txt", "notes.txt "])
    from core.models import PlanEntry
    entries = [PlanEntry(i, it, config.CAT_DOCUMENTS, config.CAT_DOCUMENTS)
               for i, it in enumerate(items)]
    dest = tmp_path / "dest"
    Planner(str(dest), Settings()).resolve(entries)
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    assert res.status == "completed" and res.done == 3, res.errors
    run = hist.load_run(res.run_id)
    assert len(run.entries) == 3
    assert hist.undo(run).restored == 3
    with open(long_path(str(src / "notes.txt ")), "rb") as fh:
        assert fh.read() == b"space"
    assert (src / "notes.txt").read_bytes() == b"plain"


@pytest.mark.parametrize("bad, field, expected", [
    ({"ignore": {"extensions": [5, "log"]}}, "ignore", ["log"]),
    ({"ignore": {"extensions": "txt"}}, "ignore", []),
    ({"skip_duplicates": "false"}, "skip_duplicates", False),
    ({"skip_duplicates": "yes please"}, "skip_duplicates", False),
    ({"optional_categories": {"audio": "false"}}, "optional_categories", False),
    ({"history_limit": True}, "history_limit", config.DEFAULT_HISTORY_LIMIT),
    ({"source": None}, "source", ""),
    ({"threshold": "0.7"}, "threshold", config.DEFAULT_THRESHOLD),
])
def test_settings_reject_bad_values(tmp_path, bad, field, expected):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    s = SettingsStore(path).load()
    value = getattr(s, field)
    if field == "ignore":
        value = value.extensions
    elif field == "optional_categories":
        value = value["audio"]
    assert value == expected


def test_settings_not_a_dict(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert SettingsStore(path).load() == Settings()


def _other_volume_dir(tmp_path: Path):
    """A scratch folder on a different drive than tmp_path (the project's drive)."""
    here = Path(__file__).resolve().parent.parent / ".pytest_xdev"
    if os.path.splitdrive(str(here))[0].lower() == os.path.splitdrive(str(tmp_path))[0].lower():
        return None
    return here


@pytest.mark.skipif(os.name != "nt", reason="Windows file locking")
def test_failed_cross_volume_undo_leaves_no_duplicates(tmp_path):
    import shutil
    import stat as stat_mod
    xdir = _other_volume_dir(tmp_path)
    if xdir is None:
        pytest.skip("needs a second drive")

    def wipe():
        def clear_ro(func, path, _exc):
            os.chmod(path, stat_mod.S_IWRITE)
            func(path)
        if xdir.exists():
            shutil.rmtree(xdir, onerror=clear_ro)
    wipe()
    try:
        src, dest, entries = build(xdir, {"a.txt": b"payload"})   # source on D:
        dest = tmp_path / "dest"                                    # destination on C:
        Planner(str(dest), Settings()).resolve(entries)
        hist = HistoryStore()
        res = Executor(hist).run(entries, "move", str(src), str(dest))
        moved = dest / "Documents" / "a.txt"
        assert res.done == 1 and moved.exists() and not (src / "a.txt").exists()
        os.chmod(moved, 0o444)                      # read-only must not block undo
        for _attempt in range(2):                   # undo fails while the file is open
            with open(moved, "rb"):
                u = hist.undo(hist.load_run(res.run_id))
            assert u.failed == 1
            assert sorted(os.listdir(src)) == []    # no a.txt / a_1.txt left behind
        u = hist.undo(hist.load_run(res.run_id))
        assert u.failed == 0 and sorted(os.listdir(src)) == ["a.txt"]
        assert (src / "a.txt").read_bytes() == b"payload" and not moved.exists()
    finally:
        wipe()
