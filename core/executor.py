"""Applies an approved plan: copy or move, with progress, cancel and journaling."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from . import config
from .fileops import (Cancelled, SourceDeleteFailed, copy_exclusive, exists, move_file,
                      next_free_path, temp_path_for)
from .history import HistoryStore, RunJournal
from .models import ExecutionResult, FileError, PlanEntry, RunEntry, RunRecord
from .utils import (absolute_path, describe_os_error, format_size, free_space, long_path,
                    norm_key, volume_of)

log = logging.getLogger(__name__)


@dataclass
class Progress:
    files_done: int
    files_total: int
    bytes_done: int
    bytes_total: int
    current: str
    elapsed: float
    eta: Optional[float]

    @property
    def fraction(self) -> float:
        if self.bytes_total > 0:
            return min(1.0, self.bytes_done / self.bytes_total)
        return self.files_done / self.files_total if self.files_total else 1.0


ProgressFn = Callable[[Progress], None]


def space_warnings(entries: list[PlanEntry], mode: str, dest_root: str) -> list[str]:
    """Check free space per destination volume. Move on the same volume needs none."""
    need: dict[str, int] = defaultdict(int)
    dest_vol = volume_of(dest_root)
    for e in entries:
        if mode == "move" and volume_of(e.item.path) == dest_vol:
            continue
        need[dest_vol] += e.item.size
    warnings = []
    for vol, needed in need.items():
        free = free_space(dest_root)
        if free is not None and needed + config.FREE_SPACE_MARGIN > free:
            warnings.append(f"Not enough free space on {vol or dest_root}: need "
                            f"{format_size(needed)}, only {format_size(free)} free.")
    return warnings


class Executor:
    def __init__(self, history: HistoryStore, history_limit: int = config.DEFAULT_HISTORY_LIMIT) -> None:
        self.history = history
        self.history_limit = history_limit

    def run(self, entries: list[PlanEntry], mode: str, source_root: str, dest_root: str,
            cancel: Optional[threading.Event] = None,
            progress: Optional[ProgressFn] = None) -> ExecutionResult:
        cancel = cancel or threading.Event()
        work = [e for e in entries if e.will_run]
        run, journal = self.history.new_run(mode, absolute_path(source_root),
                                            absolute_path(dest_root))
        result = ExecutionResult(run_id=run.run_id, status="in_progress")
        total_files = len(work)
        total_bytes = sum(e.item.size for e in work)
        start = time.monotonic()
        state = {"bytes": 0, "last": 0.0}
        done_files = 0

        def report(current: str, force: bool = False) -> None:
            now = time.monotonic()
            if progress is None or (not force and now - state["last"] < 0.08):
                return
            state["last"] = now
            elapsed = now - start
            eta = None
            if elapsed > 1.0 and state["bytes"] > 0 and total_bytes:
                rate = state["bytes"] / elapsed
                eta = (total_bytes - state["bytes"]) / rate if rate > 0 else None
            elif elapsed > 1.0 and done_files:
                eta = (total_files - done_files) * elapsed / done_files
            progress(Progress(done_files, total_files, state["bytes"], total_bytes,
                              current, elapsed, eta))

        def on_chunk(n: int) -> None:
            state["bytes"] += n
            report(current_name)

        current_name = ""
        finished = False
        journal_lost = False
        try:
            self._prepare_dest_root(dest_root, run, journal)
            for idx, entry in enumerate(work):
                if cancel.is_set():
                    break
                current_name = entry.item.name
                report(current_name, force=True)
                before_bytes = state["bytes"]
                try:
                    outcome = self._process(idx, entry, mode, run, journal, cancel, on_chunk)
                except Cancelled:
                    state["bytes"] = before_bytes
                    break
                except _JournalLost as exc:
                    # The file was placed but its record could not be written. Stop
                    # here: the run is saved as "interrupted", whose undo resolves the
                    # unconfirmed entry from the files themselves.
                    result.errors.append(FileError(
                        entry.item.path, "Done, but the run history could not be written "
                        f"({describe_os_error(exc)}); the run was stopped. It can still "
                        "be undone from History."))
                    done_files += 1
                    result.done += 1
                    result.bytes_done += entry.item.size
                    journal_lost = True
                    break
                except SourceDeleteFailed as exc:
                    # recorded as a copy inside _process; report it
                    result.errors.append(FileError(entry.item.path,
                                                   "Copied, but the original was kept "
                                                   f"({describe_os_error(exc)})"))
                    done_files += 1
                    result.done += 1
                    result.bytes_done += entry.item.size
                    state["bytes"] = before_bytes + entry.item.size
                    continue
                except _Skip as skip:
                    result.skipped += 1
                    result.errors.append(FileError(entry.item.path, str(skip)))
                    state["bytes"] = before_bytes + entry.item.size
                    continue
                except OSError as exc:
                    result.errors.append(FileError(entry.item.path, describe_os_error(exc)))
                    log.warning("Failed: %s -> %s: %s", entry.item.path, entry.dest_path, exc)
                    state["bytes"] = before_bytes + entry.item.size
                    continue
                except Exception as exc:  # noqa: BLE001 - one odd file must not end the run
                    result.errors.append(FileError(entry.item.path, f"Unexpected error: {exc}"))
                    log.exception("Unexpected failure for %s", entry.item.path)
                    state["bytes"] = before_bytes + entry.item.size
                    continue
                done_files += 1
                result.done += 1
                state["bytes"] = before_bytes + entry.item.size
                result.bytes_done += entry.item.size
                if outcome:
                    result.renamed_at_write += 1
            finished = not journal_lost
        finally:
            try:
                journal.close()
            except OSError as exc:
                log.error("Could not close the journal of %s: %s", run.run_id, exc)
                finished = False
            # An exception escaping the loop means the run stopped part-way: keep it
            # undoable as "interrupted" rather than claiming it completed.
            run.status = ("interrupted" if journal_lost else
                          "cancelled" if cancel.is_set() else
                          "completed" if finished else "interrupted")
            run.finished = datetime.now().isoformat(timespec="seconds")
            run.file_count = result.done
            run.total_bytes = result.bytes_done
            run.error_count = len(result.errors)
            self.history.update_meta(run)
            self.history.prune(self.history_limit)
            result.status = run.status
            report("", force=True)
        log.info("Run %s %s: %d done, %d skipped, %d errors", run.run_id, run.status,
                 result.done, result.skipped, len(result.errors))
        return result

    # ------------------------------------------------------------------ #
    def _prepare_dest_root(self, dest_root: str, run: RunRecord, journal: RunJournal) -> None:
        self._ensure_dir(dest_root, run, journal)
        marker = os.path.join(dest_root, config.DESTINATION_MARKER)
        if not exists(marker):
            try:
                with open(long_path(marker), "x", encoding="utf-8") as fh:
                    fh.write("Folder organised by Smart File Organizer. "
                             "Do not use it as a source folder.\n")
                try:
                    import ctypes  # hide the marker on Windows
                    ctypes.windll.kernel32.SetFileAttributesW(  # type: ignore[attr-defined]
                        long_path(marker), config.FILE_ATTRIBUTE_HIDDEN)
                except (AttributeError, OSError):
                    pass
                journal.marker(marker)
                run.markers.append(marker)
            except FileExistsError:
                pass
            except OSError as exc:
                log.debug("marker not written: %s", exc)

    @staticmethod
    def _ensure_dir(path: str, run: RunRecord, journal: RunJournal) -> None:
        missing = []
        probe = absolute_path(path)
        while not os.path.isdir(long_path(probe)):
            missing.append(probe)
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            probe = parent
        for d in reversed(missing):
            try:
                os.mkdir(long_path(d))
            except FileExistsError:
                if not os.path.isdir(long_path(d)):
                    raise
                continue
            run.created_dirs.append(d)
            journal.created_dir(d)

    def _process(self, idx: int, entry: PlanEntry, mode: str, run: RunRecord,
                 journal: RunJournal, cancel: threading.Event,
                 on_chunk: Callable[[int], None]) -> bool:
        """Returns True if the file had to be renamed at write time."""
        src = entry.item.path
        try:
            st = os.stat(long_path(src))
        except FileNotFoundError:
            raise _Skip("Skipped: the file no longer exists")
        if st.st_size != entry.item.size or st.st_mtime_ns != entry.item.mtime_ns:
            raise _Skip("Skipped: the file changed after the scan (scan again)")

        assert entry.dest_path is not None
        target_dir = os.path.dirname(entry.dest_path)
        self._ensure_dir(target_dir, run, journal)
        target = entry.dest_path
        renamed = False
        if exists(target):
            target, renamed = next_free_path(target), True

        rec = RunEntry(original_path=src, new_path=target, action=mode, size=entry.item.size,
                       category=config.CATEGORY_BY_KEY[entry.category].dest)
        cross_volume = mode == "move" and volume_of(src) != volume_of(target)
        try:
            for _attempt in range(20):
                rec.new_path = target
                rec.temp_path = temp_path_for(target)
                journal.begin(idx, rec)
                if cross_volume:
                    # The original will be deleted: the begin line must be on disk
                    # first, or a power cut could leave a move that undo cannot see.
                    journal.sync()
                try:
                    if mode == "move":
                        move_file(src, target, cancel, on_chunk, tmp=rec.temp_path)
                    else:
                        copy_exclusive(src, target, cancel, on_chunk, tmp=rec.temp_path)
                    break
                except FileExistsError:
                    if norm_key(target) == norm_key(src):
                        raise
                    target, renamed = next_free_path(target), True
                except SourceDeleteFailed:
                    rec.action = "copy"
                    entry.dest_path = target
                    self._confirm(idx, rec, journal)
                    raise
            else:
                raise FileExistsError(f"Could not find a free name for {entry.item.name}")
        except (SourceDeleteFailed, _JournalLost):
            raise       # something *was* placed: never write a "fail" line for it
        except BaseException:
            # Nothing was placed: tell undo this begin line is not a pending operation.
            journal.fail(idx)
            raise

        entry.dest_path = target
        self._confirm(idx, rec, journal)
        return renamed

    @staticmethod
    def _confirm(idx: int, rec: RunEntry, journal: RunJournal) -> None:
        rec.done = True
        try:
            st = os.stat(long_path(rec.new_path))
            rec.mtime_ns, rec.file_id = st.st_mtime_ns, int(st.st_ino or 0)
        except OSError:
            rec.mtime_ns, rec.file_id = 0, 0
        try:
            journal.done(idx, rec)
        except OSError as exc:
            raise _JournalLost(str(exc)) from exc


class _Skip(Exception):
    pass


class _JournalLost(Exception):
    """The operation succeeded but its "done" line could not be written."""


def _mtime(path: str) -> int:
    try:
        return os.stat(long_path(path)).st_mtime_ns
    except OSError:
        return 0
