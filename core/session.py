"""Headless review state: the plan, check states, filters, overrides and summary.

The UI only renders what this model says, so lazy tree loading, filters and
tri-state checkboxes are all driven by data rather than by widget state.
"""

from __future__ import annotations

import csv
import logging
import os
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Optional

from . import config
from .classifier import is_low_confidence, label_for_score
from .models import PlanEntry
from .planner import Planner, PlanStats
from .scanner import ScanResult
from .settings import Settings
from .utils import format_mtime, format_size

log = logging.getLogger(__name__)

PHOTO_CATEGORIES = (config.CAT_NOTES, config.CAT_GENERAL, config.CAT_REVIEW)


@dataclass
class Summary:
    total: int = 0
    selected: int = 0
    selected_bytes: int = 0
    excluded: int = 0
    conflicts: int = 0
    duplicates: int = 0
    low_confidence: int = 0
    skipped_scan: int = 0

    def text(self) -> str:
        parts = [f"{self.selected:,} of {self.total:,} files selected",
                 format_size(self.selected_bytes),
                 f"{self.excluded:,} excluded"]
        if self.conflicts:
            parts.append(f"{self.conflicts:,} renamed (name conflicts)")
        if self.duplicates:
            parts.append(f"{self.duplicates:,} duplicates skipped")
        if self.low_confidence:
            parts.append(f"{self.low_confidence:,} low confidence")
        if self.skipped_scan:
            parts.append(f"{self.skipped_scan:,} ignored by scan rules")
        return " · ".join(parts)


@dataclass
class Filters:
    text: str = ""
    hidden_categories: set[str] = field(default_factory=set)
    low_confidence_only: bool = False

    @property
    def active(self) -> bool:
        return bool(self.text or self.hidden_categories or self.low_confidence_only)


class ReviewSession:
    def __init__(self, settings: Settings, source: str, dest: str, mode: str,
                 entries: list[PlanEntry], scan: ScanResult, planner: Planner,
                 ocr_name: str = "none") -> None:
        self.settings = settings
        self.source = source
        self.dest = dest
        self.mode = mode
        self.entries = entries
        self.by_id = {e.id: e for e in entries}
        self.scan = scan
        self.planner = planner
        self.ocr_name = ocr_name
        self.filters = Filters()
        self.excluded_exts: set[str] = set()
        self.excluded_folders: set[str] = set()     # rel_dir values
        self.stats = PlanStats()
        self.applied = False
        self.created = datetime.now()

    # ------------------------------------------------------------------ #
    # planning
    # ------------------------------------------------------------------ #
    def replan(self, cancel: Optional[threading.Event] = None) -> PlanStats:
        self.stats = self.planner.resolve(self.entries, cancel)
        return self.stats

    def relative_dest(self, entry: PlanEntry) -> str:
        return self.planner.relative_dest(entry)

    # ------------------------------------------------------------------ #
    # filters and grouping
    # ------------------------------------------------------------------ #
    def is_low_confidence(self, entry: PlanEntry) -> bool:
        return is_low_confidence(entry, self.settings.threshold)

    def visible(self, entry: PlanEntry) -> bool:
        f = self.filters
        if entry.category in f.hidden_categories:
            return False
        if f.low_confidence_only and not (self.is_low_confidence(entry)
                                          or entry.category == config.CAT_REVIEW):
            return False
        if f.text:
            needle = f.text.lower()
            hay = f"{entry.item.name} {entry.item.rel_dir}".lower()
            if needle.startswith(".") and " " not in needle:
                return entry.item.ext == needle[1:]
            if needle not in hay:
                return False
        return True

    def visible_entries(self) -> list[PlanEntry]:
        return [e for e in self.entries if self.visible(e)]

    def groups(self) -> "OrderedDict[str, OrderedDict[str, list[PlanEntry]]]":
        """category -> rel_dir -> entries (visible only), in display order."""
        out: OrderedDict[str, OrderedDict[str, list[PlanEntry]]] = OrderedDict()
        for cat in config.CATEGORIES:
            out[cat.key] = OrderedDict()
        for e in self.entries:
            if not self.visible(e):
                continue
            out[e.category].setdefault(e.item.rel_dir, []).append(e)
        for key in list(out):
            if not out[key]:
                del out[key]
            else:
                out[key] = OrderedDict(sorted(out[key].items(), key=lambda kv: kv[0].lower()))
        return out

    def entries_in(self, category: str, rel_dir: Optional[str] = None) -> list[PlanEntry]:
        return [e for e in self.entries if e.category == category and self.visible(e)
                and (rel_dir is None or e.item.rel_dir == rel_dir)]

    @staticmethod
    def check_state(entries: Iterable[PlanEntry]) -> str:
        """``"on"``, ``"off"`` or ``"mixed"``."""
        seen_on = seen_off = False
        for e in entries:
            if e.checked:
                seen_on = True
            else:
                seen_off = True
            if seen_on and seen_off:
                return "mixed"
        return "on" if seen_on else "off"

    # ------------------------------------------------------------------ #
    # mutations (callers should replan afterwards)
    # ------------------------------------------------------------------ #
    def set_checked(self, ids: Iterable[int], value: bool) -> set[int]:
        changed = set()
        for i in ids:
            e = self.by_id.get(i)
            if e is not None and e.checked != value:
                e.checked = value
                changed.add(i)
        return changed

    def set_extension_included(self, ext: str, included: bool) -> set[int]:
        ext = ext.lower().lstrip(".")
        if included:
            self.excluded_exts.discard(ext)
        else:
            self.excluded_exts.add(ext)
        return self.set_checked([e.id for e in self.entries if e.item.ext == ext], included)

    def set_folder_included(self, rel_dir: str, included: bool) -> set[int]:
        """Include/exclude a source subfolder and everything below it."""
        prefix = rel_dir + os.sep if rel_dir else ""
        if included:
            self.excluded_folders.discard(rel_dir)
        else:
            self.excluded_folders.add(rel_dir)
        ids = [e.id for e in self.entries
               if e.item.rel_dir == rel_dir or (prefix and e.item.rel_dir.startswith(prefix))]
        return self.set_checked(ids, included)

    def override(self, ids: Iterable[int], category: str) -> set[int]:
        """Manually move photos to Notes or General."""
        changed = set()
        for i in ids:
            e = self.by_id.get(i)
            if e is None or e.item.ext not in (config.IMAGE_EXT | config.RAW_EXT):
                continue
            if e.category != category or not e.overridden:
                if e.category == config.CAT_REVIEW:
                    e.checked = True
                e.category = category
                # An explicit choice always sticks, even when it matches the automatic
                # label, so a later threshold change never silently moves the photo.
                e.overridden = True
                changed.add(i)
        return changed

    def reset_override(self, ids: Iterable[int]) -> set[int]:
        changed = set()
        for i in ids:
            e = self.by_id.get(i)
            if e is not None and e.overridden:
                e.category = e.auto_category
                e.overridden = False
                changed.add(i)
        return changed

    def set_threshold(self, threshold: float) -> set[int]:
        """Re-label analysed photos instantly (no re-scan)."""
        self.settings.threshold = threshold
        changed = set()
        for e in self.entries:
            a = e.analysis
            if a is None or a.score is None or e.category not in PHOTO_CATEGORIES:
                continue
            new = label_for_score(a.score, threshold)
            e.auto_category = new
            if not e.overridden and e.category != new:
                e.category = new
                changed.add(e.id)
        return changed

    def is_user_excluded(self, entry: PlanEntry) -> bool:
        """Excluded through "Exclude all .ext" / "Exclude folder" in this session."""
        if entry.item.ext in self.excluded_exts:
            return True
        rel = entry.item.rel_dir
        for folder in self.excluded_folders:
            if rel == folder or (folder and rel.startswith(folder + os.sep)):
                return True
        return False

    def set_organize_others(self, value: bool) -> set[int]:
        """Tick/untick the Others category; never re-includes files the user excluded
        by extension or folder. Callers should only call this when the setting changed,
        so manual ticks inside Others survive unrelated settings edits."""
        return self.set_checked([e.id for e in self.entries
                                 if e.category == config.CAT_OTHERS
                                 and not (value and self.is_user_excluded(e))], value)

    # ------------------------------------------------------------------ #
    # summaries
    # ------------------------------------------------------------------ #
    def summary(self) -> Summary:
        s = Summary(total=len(self.entries), skipped_scan=self.scan.skipped_total)
        for e in self.entries:
            if e.will_run:
                s.selected += 1
                s.selected_bytes += e.item.size
                if e.renamed:
                    s.conflicts += 1
            elif not e.checked:
                s.excluded += 1
            if e.duplicate_of:
                s.duplicates += 1
            if self.is_low_confidence(e):
                s.low_confidence += 1
        return s

    def runnable(self) -> list[PlanEntry]:
        return [e for e in self.entries if e.will_run]

    def category_counts(self) -> Counter:
        return Counter(e.category for e in self.entries)

    def extension_counts(self) -> list[tuple[str, int, int]]:
        """(ext, total, checked) sorted by total desc."""
        total: Counter = Counter()
        checked: Counter = Counter()
        for e in self.entries:
            total[e.item.ext] += 1
            if e.checked:
                checked[e.item.ext] += 1
        return sorted(((ext, n, checked[ext]) for ext, n in total.items()),
                      key=lambda t: (-t[1], t[0]))

    def export_csv(self, path: str) -> int:
        # backslashreplace: an NTFS name with an unpaired surrogate cannot be encoded
        # as UTF-8; write it as \udc80 rather than failing the whole export.
        with open(path, "w", newline="", encoding="utf-8-sig",
                  errors="backslashreplace") as fh:
            w = csv.writer(fh)
            w.writerow(["Selected", "Name", "Original path", "Size (bytes)", "Modified",
                        "Category", "Destination", "Notes score", "Low confidence",
                        "Reason", "Renamed", "Duplicate of"])
            for e in self.entries:
                a = e.analysis
                w.writerow([
                    "yes" if e.will_run else "no", e.item.name, e.item.path, e.item.size,
                    format_mtime(e.item.mtime_ns, "%Y-%m-%dT%H:%M:%S"),
                    config.CATEGORY_BY_KEY[e.category].dest,
                    e.dest_path or "", "" if not a or a.score is None else f"{a.score:.3f}",
                    "yes" if self.is_low_confidence(e) else "",
                    a.reason if a else "", "yes" if e.renamed else "", e.duplicate_of or ""])
        return len(self.entries)
