"""Regression tests for data-safety edge cases found in review."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core import config, fileops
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


# --------------------------------------------------------------------------- #
# Second review round
# --------------------------------------------------------------------------- #

def test_undo_refuses_while_destination_unavailable(tmp_path):
    """A disconnected destination must not turn the run into "undone"."""
    src, dest, entries = build(tmp_path, {"a.txt": b"aaa"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    os.rename(dest, str(dest) + "_offline")
    u = hist.undo(hist.load_run(res.run_id))
    assert u.failed == 1 and hist.list_runs()[0].status == "completed"
    os.rename(str(dest) + "_offline", dest)
    u = hist.undo(hist.load_run(res.run_id))
    assert u.restored == 1 and (src / "a.txt").read_bytes() == b"aaa"


def test_interrupted_move_of_edited_file_is_still_moved_back(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest" / "Documents"
    src.mkdir()
    dest.mkdir(parents=True)
    (dest / "r.docx").write_bytes(b"edited after the crash")        # size differs now
    rec = RunEntry(str(src / "r.docx"), str(dest / "r.docx"), "move", 5, "Documents")
    hist = HistoryStore()
    run = _fake_run(hist, "move", src, dest.parent, [rec], "interrupted")
    u = hist.undo(run)
    assert u.restored == 1 and (src / "r.docx").read_bytes() == b"edited after the crash"


def test_unresolvable_pending_entry_is_reported(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest" / "Documents"
    src.mkdir()
    dest.mkdir(parents=True)
    (src / "c.txt").write_bytes(b"12345")
    (dest / "c.txt").write_bytes(b"XXXXX")        # copy pending, content differs
    rec = RunEntry(str(src / "c.txt"), str(dest / "c.txt"), "copy", 5, "Documents")
    hist = HistoryStore()
    u = hist.undo(_fake_run(hist, "copy", src, dest.parent, [rec], "interrupted"))
    assert (dest / "c.txt").read_bytes() == b"XXXXX"
    assert u.skipped == 1 and any("kept" in m for m in u.messages)


def test_power_cut_temp_file_is_restored_not_deleted(tmp_path):
    """Original deleted, rename into place lost: the temp file is the only copy."""
    src, dest = tmp_path / "src", tmp_path / "dest" / "Videos"
    src.mkdir()
    dest.mkdir(parents=True)
    tmp = dest / ("clip.mp4" + fileops.PARTIAL_SUFFIX)
    tmp.write_bytes(b"v" * 50)
    rec = RunEntry(str(src / "clip.mp4"), str(dest / "clip.mp4"), "move", 50, "Videos")
    rec.temp_path = str(tmp)
    hist = HistoryStore()
    u = hist.undo(_fake_run(hist, "move", src, dest.parent, [rec], "interrupted"))
    assert u.restored == 1 and (src / "clip.mp4").read_bytes() == b"v" * 50


def test_journal_done_failure_stops_run_as_interrupted(tmp_path, monkeypatch):
    src, dest, entries = build(tmp_path, {"a.txt": b"a", "b.txt": b"b"})
    hist = HistoryStore()
    from core.history import RunJournal

    def broken_done(self, idx, rec):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(RunJournal, "done", broken_done)
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    monkeypatch.undo()
    assert res.status == "interrupted" and res.done == 1
    assert sorted(os.listdir(src)) == ["b.txt"]           # stopped after the first file
    u = hist.undo(hist.load_run(res.run_id))
    assert u.restored == 1 and sorted(os.listdir(src)) == ["a.txt", "b.txt"]


def test_marker_kept_while_newer_run_uses_destination(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"a"})
    hist = HistoryStore()
    r1 = Executor(hist).run(entries, "copy", str(src), str(dest))
    (src / "b.txt").write_bytes(b"bb")
    _, _, e2 = build(tmp_path, {"b.txt": b"bb"})
    r2 = Executor(hist).run(e2, "copy", str(src), str(dest))
    assert r2.done == 1
    hist.undo(hist.load_run(r1.run_id))
    assert (dest / config.DESTINATION_MARKER).exists()


def test_undo_never_deletes_last_copy_when_delete_reports_error(tmp_path, monkeypatch):
    src, dest, entries = build(tmp_path, {"only.txt": b"precious"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    real_move = fileops.move_file

    def flaky(s, d, *a, **k):          # copy back works, delete "fails" after happening
        fileops.copy_exclusive(s, d)
        os.remove(long_path(s))
        raise fileops.SourceDeleteFailed(64, "network name no longer available")
    monkeypatch.setattr("core.history.move_file", flaky)
    hist.undo(hist.load_run(res.run_id))
    monkeypatch.setattr("core.history.move_file", real_move)
    assert (src / "only.txt").read_bytes() == b"precious"


def test_retry_after_interrupted_undo_leaves_no_duplicate(tmp_path):
    src, dest, entries = build(tmp_path, {"m.txt": b"move me"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "move", str(src), str(dest))
    placed = entries[0].dest_path
    (src / "m.txt").write_bytes(b"move me")          # earlier undo copied it back...
    hist.undo(hist.load_run(res.run_id))             # ...but did not delete `placed`
    assert sorted(os.listdir(src)) == ["m.txt"] and not os.path.exists(placed)


def test_very_long_name_copies(tmp_path):
    name = "n" * 246 + ".txt"                         # 250 chars: legal on NTFS
    src, dest, entries = build(tmp_path, {name: b"hello"})
    res = Executor(HistoryStore()).run(entries, "copy", str(src), str(dest))
    assert res.done == 1 and not res.errors


def test_fat_dst_shift_is_not_a_modification(tmp_path):
    src, dest, entries = build(tmp_path, {"a.txt": b"same"})
    hist = HistoryStore()
    res = Executor(hist).run(entries, "copy", str(src), str(dest))
    run = hist.load_run(res.run_id)
    e = run.entries[0]
    st = os.stat(e.new_path)
    os.utime(e.new_path, ns=(st.st_atime_ns, st.st_mtime_ns + 3600 * 10**9))   # +1 h
    assert hist.copy_concern(e) is None
    with open(e.new_path, "wb") as fh:                # real edit, same size
        fh.write(b"diff")
    assert hist.copy_concern(e) == "modified after the run"


def test_format_mtime_never_raises():
    from core.utils import format_mtime
    assert format_mtime(-86400 * 10**9).startswith("1969-12-31")
    assert format_mtime(0)
    assert format_mtime(10**30) == "—"


def test_validation_long_paths_and_unwritable_parent(tmp_path, monkeypatch):
    from core import scanner
    from core.scanner import validate_folders
    deep = tmp_path
    while len(str(deep)) < 300:
        deep = deep / ("x" * 40)
    os.makedirs(long_path(str(deep / "src")))
    with open(long_path(str(deep / "src" / "f.txt")), "w") as fh:
        fh.write("x")
    v = validate_folders(str(deep / "src"), str(deep / "dest"), probe_write=True)
    assert v.ok, v.errors
    monkeypatch.setattr(scanner, "is_writable_dir", lambda p: False)
    v = validate_folders(str(deep / "src"), str(deep / "dest"), probe_write=True)
    assert not v.ok and "cannot be created" in v.errors[0]


def test_validation_input_forms(tmp_path):
    from core.scanner import validate_folders
    from core.utils import clean_folder_input
    (tmp_path / "src").mkdir()
    (tmp_path / "file.txt").write_text("x")
    assert clean_folder_input("D:") == "D:\\"
    assert clean_folder_input(' "C:\\a\\b\\" ') == "C:\\a\\b"
    assert "full path" in validate_folders("src", str(tmp_path / "d")).errors[0]
    v = validate_folders(str(tmp_path / "src"), str(tmp_path / "file.txt"))
    assert v.errors == ["The destination is a file, not a folder."]


def test_rooted_path_without_drive_gets_one():
    from core.utils import long_path as lp, norm_key
    assert os.path.splitdrive(norm_key("\\Data\\x"))[0]
    assert lp("\\Data\\x")[4:6].endswith(":")


# --------------------------------------------------------------------------- #
# Third review round
# --------------------------------------------------------------------------- #

SURROGATE = "bad\udc80name"


def test_cache_handles_unpaired_surrogate_paths(tmp_path):
    from core.cache import AnalysisCache
    from core.models import ImageAnalysis
    cache = AnalysisCache(tmp_path / "cache.db")
    path = str(tmp_path / (SURROGATE + ".jpg"))
    cache.put(path, 10, 123, 0, ImageAnalysis(score=0.8, reason="r"))
    got = cache.get(path, 10, 123, 0)
    assert got is not None and got.score == 0.8
    assert cache.get(str(tmp_path / "other.jpg"), 10, 123, 0) is None
    cache.close()


def test_csv_export_with_unpaired_surrogate_name(tmp_path):
    from core.scanner import ScanResult
    from core.session import ReviewSession
    e = make_entry(tmp_path, 0, "x.txt")
    e.item.name = SURROGATE + ".txt"
    e.item.path = str(tmp_path / e.item.name)
    planner = Planner(str(tmp_path / "dest"), Settings())
    s = ReviewSession(Settings(), str(tmp_path / "src"), str(tmp_path / "dest"), "copy",
                      [e], ScanResult(), planner)
    s.replan()
    out = tmp_path / "plan.csv"
    assert s.export_csv(str(out)) == 1
    assert "bad\\udc80name.txt" in out.read_text(encoding="utf-8-sig")


def test_find_tesseract_accepts_quoted_path(tmp_path):
    from core.image_analyzer import find_tesseract
    exe = tmp_path / "Tesseract OCR" / "tesseract.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    assert find_tesseract(f'  "{exe}"  ') == str(exe)


def test_local_tessdata_beats_global_prefix(tmp_path, monkeypatch):
    from core.image_analyzer import TesseractOcr
    (tmp_path / "tessdata").mkdir()
    monkeypatch.setenv("TESSDATA_PREFIX", r"C:\elsewhere\old")
    ocr = TesseractOcr(str(tmp_path / "tesseract.exe"))
    assert ocr._env["TESSDATA_PREFIX"] == str(tmp_path / "tessdata")
    ocr2 = TesseractOcr(str(tmp_path / "nolocal" / "tesseract.exe"))
    assert ocr2._env["TESSDATA_PREFIX"] == r"C:\elsewhere\old"


def test_root_folder_with_trailing_dot_is_used_as_is(tmp_path):
    """abspath would turn "src." into "src" - a different folder."""
    from core.scanner import Scanner, validate_folders
    dotted = str(tmp_path / "src") + "."
    plain = tmp_path / "src"
    plain.mkdir()
    (plain / "wrong.txt").write_text("x")
    os.makedirs(long_path(dotted))
    with open(long_path(os.path.join(dotted, "right.txt")), "w") as fh:
        fh.write("y")
    dest = str(tmp_path / "dest") + "."
    assert validate_folders(dotted, dest).ok
    res = Scanner(Settings()).scan(dotted, dest)
    assert [i.name for i in res.items] == ["right.txt"]
    planner = Planner(dest, Settings())
    assert planner.dest_root.endswith("dest.")
    e = res.items[0]
    from core.models import PlanEntry
    entries = [PlanEntry(0, e, config.CAT_DOCUMENTS, config.CAT_DOCUMENTS)]
    planner.resolve(entries)
    r = Executor(HistoryStore()).run(entries, "copy", dotted, dest)
    assert r.done == 1
    assert os.path.exists(long_path(os.path.join(dest, "Documents", "right.txt")))
    assert not os.path.exists(tmp_path / "dest")


def test_log_keeps_lines_with_unpaired_surrogates(tmp_path):
    import logging
    from core import utils
    path = utils.setup_logging()
    try:
        logging.getLogger("t").warning("Failed: %s", "C:\\x\\bad\udc80name.jpg")
        for h in logging.getLogger().handlers:
            h.flush()
        assert "bad\\udc80name.jpg" in path.read_text(encoding="utf-8")
    finally:
        root = logging.getLogger()
        for h in list(root.handlers):
            if isinstance(h, logging.handlers.RotatingFileHandler):
                root.removeHandler(h)
                h.close()


def test_reveal_long_path_opens_folder_not_file(tmp_path, monkeypatch):
    from core import utils
    folder = tmp_path
    while len(str(folder)) < 280:
        folder = folder / ("d" * 40)
    os.makedirs(long_path(str(folder)))
    f = folder / "a.txt"
    with open(long_path(str(f)), "w") as fh:
        fh.write("x")
    opened, launched = [], []
    monkeypatch.setattr(utils, "open_folder", opened.append)
    monkeypatch.setattr(utils.subprocess, "Popen", lambda *a, **k: launched.append(a))
    utils.reveal_file(str(f))
    assert opened == [str(folder)] and not launched
    utils.reveal_file(str(tmp_path / "short.txt"))     # missing short path: its folder
    assert opened[-1] == str(tmp_path)
