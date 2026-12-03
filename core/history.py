"""Run history (crash-safe journal) and undo.

Layout in ``%APPDATA%/SmartFileOrganizer/history/``::

    index.json          {"version": 2, "runs": [<run meta>, ...]}   (atomic writes)
    <run>.jsonl         append-only journal: begin / done / dir / marker lines

A ``begin`` line is written before every file operation and a ``done`` line after
it, so even a crash mid-run leaves enough information to undo.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from . import config
from .fileops import (PARTIAL_SUFFIX, Cancelled, SourceDeleteFailed, exists, move_file,
                      next_free_path, remove_own_file)
from .models import RunEntry, RunRecord, UndoResult
from .utils import (atomic_write_json, describe_os_error, long_path, norm_key, read_json,
                    same_file_content)

log = logging.getLogger(__name__)


def _volume_root(path: str) -> str:
    """``D:\\`` or ``\\\\server\\share\\`` for a stored run root ("" if unknown)."""
    if not path:
        return ""
    drive = os.path.splitdrive(path)[0]
    return drive + os.sep if drive else ""

UNDOABLE = ("completed", "cancelled", "interrupted")


def _safe_file_id(run_id: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]", "-", run_id)


class RunJournal:
    """Append-only journal for one run. Flushes every line, fsyncs periodically."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh = open(path, "a", encoding="utf-8")
        self._lock = threading.Lock()
        self._last_sync = time.monotonic()

    def write(self, record: dict[str, Any]) -> None:
        # ASCII-only lines: a torn line can never split a multi-byte character, and
        # names with unpaired surrogates (legal on NTFS) can always be written.
        line = json.dumps(record, ensure_ascii=True)
        with self._lock:
            self._fh.write(line + "\n")
            self._fh.flush()
            now = time.monotonic()
            if now - self._last_sync > 1.0:
                os.fsync(self._fh.fileno())
                self._last_sync = now

    def sync(self) -> None:
        with self._lock:
            self._fh.flush()
            os.fsync(self._fh.fileno())
            self._last_sync = time.monotonic()

    def begin(self, index: int, entry: RunEntry) -> None:
        self.write({"t": "begin", "i": index, **entry.to_dict()})

    def done(self, index: int, entry: RunEntry) -> None:
        self.write({"t": "done", "i": index, **entry.to_dict()})

    def fail(self, index: int) -> None:
        """The operation begun as ``index`` failed and placed nothing."""
        self.write({"t": "fail", "i": index})

    def created_dir(self, path: str) -> None:
        self.write({"t": "dir", "path": path})

    def marker(self, path: str) -> None:
        self.write({"t": "marker", "path": path})

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.flush()
                os.fsync(self._fh.fileno())
            except OSError:
                pass
            self._fh.close()


class HistoryStore:
    def __init__(self, directory: Optional[Path] = None) -> None:
        self.dir = directory or (config.app_data_dir() / "history")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "index.json"
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ #
    # index
    # ------------------------------------------------------------------ #
    def _read_index(self) -> list[dict[str, Any]]:
        data = read_json(self.index_path, {"runs": []})
        runs = data.get("runs") if isinstance(data, dict) else None
        return [r for r in (runs or []) if isinstance(r, dict) and r.get("run_id")]

    def _write_index(self, runs: list[dict[str, Any]]) -> None:
        atomic_write_json(self.index_path, {"version": 2, "runs": runs})

    def list_runs(self) -> list[RunRecord]:
        """Newest first."""
        with self._lock:
            return [RunRecord.from_meta(m) for m in reversed(self._read_index())]

    def journal_path(self, run_id: str) -> Path:
        return self.dir / f"{_safe_file_id(run_id)}.jsonl"

    def new_run(self, mode: str, source_root: str, dest_root: str) -> tuple[RunRecord, RunJournal]:
        run_id = datetime.now().isoformat(timespec="seconds") + "-" + secrets.token_hex(2)
        run = RunRecord(run_id=run_id, mode=mode, source_root=source_root,
                        dest_root=dest_root, status="in_progress",
                        started=datetime.now().isoformat(timespec="seconds"))
        with self._lock:
            runs = self._read_index()
            runs.append(run.meta())
            self._write_index(runs)
        return run, RunJournal(self.journal_path(run_id))

    def update_meta(self, run: RunRecord) -> None:
        with self._lock:
            runs = self._read_index()
            for i, m in enumerate(runs):
                if m.get("run_id") == run.run_id:
                    runs[i] = run.meta()
                    break
            else:
                runs.append(run.meta())
            self._write_index(runs)

    def recover_interrupted(self) -> int:
        """Mark runs left ``in_progress`` by a crash as ``interrupted``.

        Their index entry still has the start-of-run totals (0 files), so the real
        counts are rebuilt from the journal for History and the undo prompt.
        """
        stuck = [m["run_id"] for m in self._read_index() if m.get("status") == "in_progress"]
        totals: dict[str, tuple[int, int]] = {}
        for run_id in stuck:
            run = self.load_run(run_id)
            if run is not None:                       # confirmed operations only
                totals[run_id] = (len(run.entries), sum(e.size for e in run.entries))
        with self._lock:
            runs = self._read_index()
            changed = 0
            for m in runs:
                if m.get("status") == "in_progress":
                    m["status"] = "interrupted"
                    if m["run_id"] in totals:
                        m["file_count"], m["total_bytes"] = totals[m["run_id"]]
                    changed += 1
            if changed:
                self._write_index(runs)
                log.warning("Marked %d crashed run(s) as interrupted", changed)
            return changed

    def prune(self, limit: int) -> None:
        with self._lock:
            runs = self._read_index()
            if len(runs) <= limit:
                return
            drop, keep = runs[:-limit], runs[-limit:]
            for m in drop:
                try:
                    self.journal_path(m["run_id"]).unlink(missing_ok=True)
                except OSError as exc:
                    log.debug("could not delete journal: %s", exc)
            self._write_index(keep)

    def latest_undoable(self) -> Optional[RunRecord]:
        for run in self.list_runs():
            if run.status in UNDOABLE:
                return run
        return None

    # ------------------------------------------------------------------ #
    # full run
    # ------------------------------------------------------------------ #
    def load_run(self, run_id: str) -> Optional[RunRecord]:
        meta = next((m for m in self._read_index() if m.get("run_id") == run_id), None)
        if meta is None:
            return None
        run = RunRecord.from_meta(meta)
        begun: dict[int, RunEntry] = {}
        done: dict[int, RunEntry] = {}
        failed: set[int] = set()
        dirs: list[str] = list(run.created_dirs)
        try:
            # errors="replace": journals written by older versions were UTF-8 and a
            # torn line could end inside a multi-byte character.
            with open(self.journal_path(run_id), "r", encoding="utf-8",
                      errors="replace") as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                        kind = rec.get("t")
                    except (ValueError, AttributeError):
                        continue          # torn last line after a crash
                    if kind in ("begin", "done"):
                        try:
                            entry = RunEntry(
                                original_path=rec["original_path"], new_path=rec["new_path"],
                                action=rec.get("action", run.mode),
                                size=int(rec.get("size", 0)),
                                category=rec.get("category", ""), done=kind == "done",
                                mtime_ns=int(rec.get("mtime_ns") or 0),
                                file_id=int(rec.get("file_id") or 0),
                                temp_path=rec.get("temp_path") or "")
                            idx = int(rec["i"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        (done if kind == "done" else begun)[idx] = entry
                        if kind == "begin":
                            failed.discard(idx)          # a retry with a new name
                    elif kind == "fail":
                        try:
                            failed.add(int(rec["i"]))
                        except (KeyError, TypeError, ValueError):
                            continue
                    elif kind == "dir" and rec.get("path") not in dirs:
                        dirs.append(rec["path"])
                    elif kind == "marker" and rec.get("path"):
                        run.markers.append(rec["path"])
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.error("Could not read journal for %s: %s", run_id, exc)
        run.created_dirs = dirs
        run.entries = [done[i] for i in sorted(done)]
        # Begun but neither confirmed nor failed: only possible after a crash.
        run.pending = [begun[i] for i in sorted(begun) if i not in done and i not in failed]
        return run

    # ------------------------------------------------------------------ #
    # undo
    # ------------------------------------------------------------------ #
    def find_modified_copies(self, run: RunRecord) -> list[RunEntry]:
        """Copies that undo should not delete without asking: modified since the run,
        replaced by a different file (file ID changed), or whose original is gone
        (the copy may now be the only one). See :meth:`copy_concern`."""
        return [e for e in run.entries if e.action == "copy" and exists(e.new_path)
                and self.copy_concern(e) is not None]

    def undo(self, run: RunRecord, delete_modified: bool = False,
             cancel: Optional[threading.Event] = None,
             progress: Optional[Callable[[int, int, str], None]] = None) -> UndoResult:
        res = UndoResult()
        if run.status not in UNDOABLE:
            res.messages.append(f"Run is '{run.status}' and cannot be undone.")
            return res

        # A disconnected drive (USB stick, sleeping NAS, VPN down) makes every file look
        # "missing": undoing then would mark the run undone, and it could never be
        # undone once the drive is back. Refuse and keep the run undoable instead.
        # The destination folder itself must be there (every file to undo lives in
        # it); for the source only its drive is required, since the user may have
        # removed the emptied source folder (undo recreates it).
        if run.dest_root and not os.path.isdir(long_path(run.dest_root)):
            res.failed += 1
            res.messages.append(f"The destination folder {run.dest_root} is not available. "
                                "Reconnect its drive and try again; the run stays undoable.")
        anchor = _volume_root(run.source_root)
        if anchor and not os.path.isdir(long_path(anchor)):
            res.failed += 1
            res.messages.append(f"The source drive {anchor} is not available. "
                                "Reconnect it and try again; the run stays undoable.")
        if res.failed:
            return res

        work: list[RunEntry] = list(run.entries)
        # Only a crash leaves operations begun but neither confirmed nor failed; for
        # any other run such lines are ignored, so undo can never pick up a file the
        # user put there later.
        if run.status == "interrupted":
            for p in run.pending:
                recovered, note = self._recover_pending(p)
                if recovered is not None:
                    work.append(recovered)
                elif note:
                    res.skipped += 1
                    res.messages.append(note)

        total = len(work)
        for i, e in enumerate(reversed(work), 1):
            if cancel is not None and cancel.is_set():
                res.messages.append("Undo was cancelled; the run stays undoable.")
                break
            if progress is not None:
                progress(i, total, os.path.basename(e.new_path))
            try:
                if e.action == "move":
                    self._undo_move(e, res)
                else:
                    self._undo_copy(e, res, delete_modified)
            except Cancelled:
                break
            except OSError as exc:
                res.failed += 1
                res.messages.append(f"{e.new_path}: {describe_os_error(exc)}")
                log.warning("undo failed for %s: %s", e.new_path, exc)
        else:
            self._remove_created_dirs(run, res)
            run.undo_summary = res.summary()
            if res.failed == 0:
                run.status = "undone"     # failures keep the run undoable for a retry
            self.update_meta(run)
            log.info("Undo %s: %s", run.run_id, res.summary())
            return res

        run.undo_summary = res.summary() + " (partial)"
        self.update_meta(run)
        return res

    @staticmethod
    def _recover_pending(p: RunEntry) -> tuple[Optional[RunEntry], Optional[str]]:
        """Work out what a crash-interrupted operation actually did.

        Returns ``(entry to undo, None)``, ``(None, None)`` when nothing was placed,
        or ``(None, note)`` when it cannot be resolved safely (reported, never
        silent). A file at ``new_path`` is only treated as a deletable duplicate when
        it is byte-identical to the original; moving a file back never deletes.
        """
        original_there = exists(p.original_path)
        placed = exists(p.new_path)
        temps = [t for t in {p.temp_path, p.new_path + PARTIAL_SUFFIX} - {""} if exists(t)]
        if p.action == "move" and not original_there and not placed:
            # Power cut in a cross-volume move after the original was deleted but
            # before the rename into place reached the disk: the complete temp file
            # is now the only copy. Move it back instead of deleting it.
            for t in temps:
                try:
                    if os.stat(long_path(t)).st_size == p.size:
                        p.new_path, p.done, p.mtime_ns, p.file_id = t, True, 0, 0
                        return p, None
                except OSError:
                    continue
        for t in temps:
            # A temp file is only junk while a complete copy exists elsewhere.
            if original_there or placed:
                try:
                    remove_own_file(t)
                except OSError:
                    pass
            else:
                return None, f"Not undone, kept for you to check: {t}"
        if not placed:
            return None, None
        if p.action == "move" and not original_there:
            # The move completed (the file may have been edited since; moving it
            # back is still safe because nothing is deleted).
            p.done, p.mtime_ns, p.file_id = True, 0, 0
            return p, None
        if original_there and same_file_content(p.original_path, p.new_path):
            # A finished copy, or a cross-volume move that stopped before the
            # original was deleted: either way new_path is our duplicate.
            try:
                st = os.stat(long_path(p.new_path))
            except OSError:
                return None, f"Not undone (could not be read): {p.new_path}"
            p.action = "copy"
            p.done, p.mtime_ns, p.file_id = True, st.st_mtime_ns, int(st.st_ino or 0)
            return p, None
        return None, ("Not undone (the run was interrupted and this file could not be "
                      f"confirmed as its copy), kept: {p.new_path}")

    @staticmethod
    def _undo_move(e: RunEntry, res: UndoResult) -> None:
        if not exists(e.new_path):
            res.skipped += 1
            res.messages.append(f"Missing (already moved or deleted): {e.new_path}")
            return
        target = e.original_path
        os.makedirs(long_path(os.path.dirname(target)), exist_ok=True)
        # Leftover from an earlier undo interrupted mid-copy (never longer than the
        # file, and the full file is still at new_path): ours to clean up.
        stale = target + PARTIAL_SUFFIX
        try:
            if exists(stale) and os.stat(long_path(stale)).st_size <= e.size:
                remove_own_file(stale)
        except OSError:
            pass
        if exists(target):
            if same_file_content(target, e.new_path):
                # An earlier undo already copied it back but stopped before removing
                # the organised file: just remove that duplicate (same bytes exist).
                remove_own_file(e.new_path)
                res.restored += 1
                return
            target = next_free_path(target)
            res.renamed += 1
            res.messages.append(f"Original location was occupied; restored as {target}")
        for _ in range(5):
            try:
                move_file(e.new_path, target, force_delete_source=True)
                res.restored += 1
                return
            except FileExistsError:
                target = next_free_path(target)
            except SourceDeleteFailed:
                # Cross-volume: the copy back worked but removing the organised file
                # reported an error. Only drop the copy we just made while the
                # organised file is verifiably still there: a delete can fail *after*
                # it happened (e.g. a lost network reply), and then the restored
                # file is the only copy.
                if exists(e.new_path) and same_file_content(target, e.new_path):
                    try:
                        remove_own_file(target)
                    except OSError:
                        pass
                    raise
                res.restored += 1
                return
        raise FileExistsError(f"No free name to restore {e.original_path}")

    @staticmethod
    def copy_concern(e: RunEntry, st: Optional[os.stat_result] = None) -> Optional[str]:
        """Why deleting this copy needs the user's OK, or None if it is safe."""
        try:
            st = st or os.stat(long_path(e.new_path))
        except OSError:
            return None
        if st.st_size != e.size:
            return "modified after the run"
        if e.mtime_ns and st.st_mtime_ns != e.mtime_ns:
            # FAT/exFAT drives store local time, so a daylight-saving change shifts
            # every mtime by an hour. Still byte-identical to the original = ours.
            if not (exists(e.original_path) and same_file_content(e.original_path,
                                                                  e.new_path)):
                return "modified after the run"
        if e.file_id and st.st_ino and int(st.st_ino) != e.file_id:
            return "replaced by a different file"
        if not exists(e.original_path):
            return "its original no longer exists"
        return None

    @staticmethod
    def _undo_copy(e: RunEntry, res: UndoResult, delete_modified: bool) -> None:
        if not exists(e.new_path):
            res.skipped += 1
            return
        concern = HistoryStore.copy_concern(e, os.stat(long_path(e.new_path)))
        if concern and not delete_modified:
            res.skipped += 1
            res.messages.append(f"Kept ({concern}): {e.new_path}")
            return
        remove_own_file(e.new_path)
        res.restored += 1

    def _dest_in_use_by_other_run(self, run: RunRecord) -> bool:
        key = norm_key(run.dest_root)
        return any(r.run_id != run.run_id and r.status in UNDOABLE
                   and norm_key(r.dest_root) == key for r in self.list_runs())

    def _remove_created_dirs(self, run: RunRecord, res: UndoResult) -> None:
        markers = {norm_key(p) for p in run.markers}
        for d in sorted(set(run.created_dirs), key=lambda p: p.count(os.sep), reverse=True):
            try:
                names = os.listdir(long_path(d))
            except OSError:
                continue
            if names == [config.DESTINATION_MARKER] and \
                    norm_key(os.path.join(d, config.DESTINATION_MARKER)) in markers:
                try:
                    remove_own_file(os.path.join(d, config.DESTINATION_MARKER))
                    names = []
                except OSError:
                    pass
            if names:
                continue
            try:
                os.rmdir(long_path(d))
                res.removed_dirs += 1
            except OSError:
                pass
        # A marker this run wrote into a pre-existing destination folder: remove it once
        # none of the files this run placed remain (e.g. kept modified copies or failed
        # restores keep the folder marked as a managed destination).
        # Another run that can still be undone uses the same destination: its files
        # are there, so the folder must stay marked (it must not become a source).
        if run.markers and not any(exists(e.new_path) for e in run.entries + run.pending
                                   if e.done) and not self._dest_in_use_by_other_run(run):
            for m in run.markers:
                if exists(m):
                    try:
                        remove_own_file(m)
                    except OSError:
                        pass
