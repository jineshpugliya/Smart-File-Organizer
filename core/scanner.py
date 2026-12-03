"""Read-only folder walk with skip rules.

Never follows symlinks or junctions, never touches cloud-only placeholders
(which would trigger a download), and never descends into the destination.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import stat
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import config
from .models import FileItem
from .settings import IgnoreList, Settings
from .utils import (absolute_path, clean_folder_input, file_attributes, file_ext,
                    is_within, is_writable_dir, long_path, norm_key, plain_path)

log = logging.getLogger(__name__)

ProgressFn = Callable[[int, str], None]   # (files_found, current_folder)


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class ScanResult:
    items: list[FileItem] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    folders: int = 0
    cancelled: bool = False

    @property
    def skipped_total(self) -> int:
        return sum(self.skipped.values())


def find_destination_marker(path: str) -> Optional[str]:
    """Return the managed destination root containing ``path``, if any."""
    probe = plain_path(long_path(path))          # absolute, trailing dots kept
    while True:
        if os.path.isfile(long_path(os.path.join(probe, config.DESTINATION_MARKER))):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            return None
        probe = parent


def validate_folders(source: str, dest: str, mode: str = "copy",
                     probe_write: bool = False) -> ValidationResult:
    """Check the folder pair. Read-only unless ``probe_write`` is set: the write test
    creates and deletes a temp file, so it is only used right before Apply (live
    validation and Scan must never touch the user's folders)."""
    res = ValidationResult()
    source, dest = clean_folder_input(source), clean_folder_input(dest)
    # every check goes through long_path: plain calls fail beyond 260 characters
    if not source:
        res.errors.append("Pick a source folder to begin.")
    elif not os.path.isabs(source):
        res.errors.append("Enter the full path of the source folder (for example D:\\Photos).")
    elif not os.path.isdir(long_path(source)):
        res.errors.append("The source folder does not exist.")
    dest_parent = ""                     # set when the destination must be created
    if not dest:
        res.errors.append("Pick a destination folder.")
    elif not os.path.isabs(dest):
        res.errors.append("Enter the full path of the destination folder "
                          "(for example D:\\Organized).")
    elif not os.path.isdir(long_path(dest)):
        parent = os.path.dirname(dest)
        if os.path.lexists(long_path(dest)):
            res.errors.append("The destination is a file, not a folder.")
        elif parent != dest and os.path.isdir(long_path(parent)):
            dest_parent = parent
            res.warnings.append("Destination doesn't exist yet; it will be created on Apply.")
        else:
            res.errors.append("The destination folder does not exist.")
    if res.errors:
        return res
    if norm_key(source) == norm_key(dest):
        res.errors.append("Source and destination must be different folders.")
        return res
    if is_within(dest, source):
        res.errors.append("The destination cannot be inside the source folder "
                          "(it would be scanned again and again).")
        return res
    managed = find_destination_marker(source)
    if managed:
        res.errors.append(f"The source is inside an organized destination ({managed}). "
                          "Pick a different source folder.")
        return res
    if is_within(source, dest):
        res.warnings.append("The source is inside the destination folder.")
    if not os.access(long_path(source), os.R_OK):
        res.errors.append("The source folder cannot be read.")
    if probe_write:
        if dest_parent:
            if not is_writable_dir(dest_parent):
                res.errors.append("The destination folder cannot be created: no write "
                                  f"access to {dest_parent}.")
        elif not is_writable_dir(dest):
            res.errors.append("The destination folder is not writable.")
        if mode == "move" and not res.errors and not is_writable_dir(source):
            res.errors.append("Move mode needs write access to the source folder.")
    return res


_SKIP_PATTERN_RE = re.compile("|".join(fnmatch.translate(p.lower())
                                      for p in config.SKIP_FILE_PATTERNS))


class _IgnoreMatcher:
    """The user's ignore list, precompiled once per scan (the walk is hot code)."""

    def __init__(self, ignore: IgnoreList) -> None:
        self.exts = {e.lower() for e in ignore.extensions}
        pats = [fnmatch.translate(p.lower()) for p in ignore.patterns]
        self.pattern = re.compile("|".join(pats)).match if pats else None
        self.folder_names: set[str] = set()
        self.folder_keys: set[str] = set()
        for f in ignore.folders:
            if os.sep in f or "/" in f or ":" in f:
                self.folder_keys.add(norm_key(f))
            else:
                self.folder_names.add(f.lower())

    def file(self, lname: str, ext: str) -> bool:
        if ext and ext in self.exts:
            return True
        return bool(self.pattern and self.pattern(lname))

    def folder(self, lname: str, path: str) -> bool:
        if lname in self.folder_names:
            return True
        return bool(self.folder_keys) and norm_key(path) in self.folder_keys


class Scanner:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def scan(self, source: str, dest: str, cancel: Optional[threading.Event] = None,
             progress: Optional[ProgressFn] = None) -> ScanResult:
        result = ScanResult()
        source = absolute_path(source)      # keeps a trailing dot/space in the name
        dest_key = norm_key(dest) if dest else ""
        ignore = _IgnoreMatcher(self.settings.ignore)
        skip_hidden = self.settings.skip_hidden
        recursive = self.settings.include_subfolders
        skip_names = config.SKIP_FILE_NAMES | {config.DESTINATION_MARKER}
        skip_match = _SKIP_PATTERN_RE.match
        hidden_mask = config.FILE_ATTRIBUTE_HIDDEN | config.FILE_ATTRIBUTE_SYSTEM
        last_report = 0.0

        stack: list[str] = [source]
        while stack:
            if cancel is not None and cancel.is_set():
                result.cancelled = True
                break
            folder = stack.pop()
            result.folders += 1
            try:
                with os.scandir(long_path(folder)) as it:
                    entries = list(it)
            except OSError as exc:
                result.errors.append(f"{folder}: {exc.strerror or exc}")
                result.skipped["unreadable folder"] += 1
                continue

            rel_dir = os.path.relpath(folder, source)       # once per folder
            rel_dir = "" if rel_dir == "." else rel_dir
            subdirs: list[str] = []
            for entry in entries:
                full = os.path.join(folder, entry.name)
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    result.skipped["unreadable"] += 1
                    log.debug("stat failed for %s: %s", full, exc)
                    continue
                attrs = file_attributes(st)

                if stat.S_ISLNK(st.st_mode) or attrs & config.FILE_ATTRIBUTE_REPARSE_POINT:
                    # Symlinks and junctions. Cloud placeholders are also reparse
                    # points, so classify them separately for a clearer summary.
                    if attrs & config.CLOUD_PLACEHOLDER_MASK:
                        result.skipped["cloud-only (not downloaded)"] += 1
                    else:
                        result.skipped["link / junction"] += 1
                    continue

                if stat.S_ISDIR(st.st_mode):
                    if not recursive:
                        continue
                    lname = entry.name.lower()
                    if lname in config.SKIP_DIR_NAMES:
                        result.skipped["system folder"] += 1
                        continue
                    if dest_key and norm_key(full) == dest_key:
                        result.skipped["destination folder"] += 1
                        continue
                    if skip_hidden and (attrs & (config.FILE_ATTRIBUTE_HIDDEN
                                                 | config.FILE_ATTRIBUTE_SYSTEM)):
                        result.skipped["hidden folder"] += 1
                        continue
                    if skip_hidden and entry.name.startswith(".") and len(entry.name) > 1:
                        result.skipped["hidden folder"] += 1
                        continue
                    if ignore.folder(lname, full):
                        result.skipped["ignore list"] += 1
                        continue
                    subdirs.append(full)
                    continue

                if not stat.S_ISREG(st.st_mode):
                    result.skipped["special file"] += 1
                    continue

                name = entry.name
                lname = name.lower()
                if attrs & config.CLOUD_PLACEHOLDER_MASK:
                    result.skipped["cloud-only (not downloaded)"] += 1
                    continue
                if skip_hidden and attrs & hidden_mask:
                    result.skipped["hidden / system"] += 1
                    continue
                if lname in skip_names or skip_match(lname):
                    result.skipped["system / temporary"] += 1
                    continue
                if skip_hidden and name.startswith(".") and len(name) > 1:
                    result.skipped["hidden / system"] += 1
                    continue
                ext = file_ext(name)
                if ignore.file(lname, ext):
                    result.skipped["ignore list"] += 1
                    continue

                result.items.append(FileItem(
                    path=plain_path(full), rel_dir=rel_dir, name=name, ext=ext,
                    size=int(st.st_size), mtime_ns=int(st.st_mtime_ns)))

            # Depth-first, alphabetical order (reverse because we pop from the end).
            subdirs.sort(key=str.lower, reverse=True)
            stack.extend(subdirs)

            now = time.monotonic()
            if progress is not None and now - last_report > 0.1:
                last_report = now
                progress(len(result.items), folder)

        if progress is not None:
            progress(len(result.items), "")
        result.items.sort(key=lambda i: (i.rel_dir.lower(), i.name.lower()))
        log.info("Scan of %s: %d files, %d skipped, %d folders%s", source,
                 len(result.items), result.skipped_total, result.folders,
                 " (cancelled)" if result.cancelled else "")
        return result
