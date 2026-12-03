"""Builds destination paths, resolves name collisions and finds duplicates.

Resolution is deterministic and cheap enough to rerun after every exclusion or
override: directory listings and file hashes are cached per planner.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Optional

from . import config
from .models import PlanEntry
from .settings import Settings
from .utils import absolute_path, full_hash, long_path, norm_key, quick_hash, suffixed_name

log = logging.getLogger(__name__)

_CAT_ORDER = {c.key: i for i, c in enumerate(config.CATEGORIES)}
# normcase for a single file name: on Windows that is just lower() (names hold no
# slashes), and str.lower is ~3x faster than os.path.normcase in this hot loop.
_ncase = str.lower if os.name == "nt" else os.path.normcase


@dataclass
class PlanStats:
    conflicts: int = 0
    duplicates: int = 0


class Planner:
    def __init__(self, dest_root: str, settings: Settings) -> None:
        self.dest_root = absolute_path(dest_root)   # trailing dot/space kept
        self.settings = settings
        self._listings: dict[str, dict[str, tuple[str, int, int]]] = {}
        self._size_index: dict[str, dict[int, list[tuple[str, int, int]]]] = {}
        # (dest dir key, size) -> quick hash -> destination files; built lazily
        self._quick_index: dict[tuple[str, int], dict[str, list[tuple[str, int, int]]]] = {}
        self._hashes: dict[tuple[str, int, int], tuple[Optional[str], Optional[str]]] = {}

    # ------------------------------------------------------------------ #
    def target_dir(self, entry: PlanEntry) -> str:
        cat = config.CATEGORY_BY_KEY[entry.category]
        parts = [self.dest_root, *cat.dest.split("/")]
        if self.settings.preserve_structure and entry.item.rel_dir:
            parts.extend(p for p in entry.item.rel_dir.replace("/", os.sep).split(os.sep) if p)
        return os.path.join(*parts)

    def relative_dest(self, entry: PlanEntry) -> str:
        """Destination relative to the destination root (for display)."""
        if entry.dest_path:
            root = self.dest_root.rstrip(os.sep) + os.sep
            if entry.dest_path.startswith(root):          # fast path (no relpath)
                return entry.dest_path[len(root):]
            return os.path.relpath(entry.dest_path, self.dest_root)
        return os.path.relpath(os.path.join(self.target_dir(entry), entry.item.name),
                               self.dest_root)

    def refresh(self) -> None:
        """Forget cached directory listings (call after files changed on disk)."""
        self._listings.clear()
        self._size_index.clear()
        self._quick_index.clear()

    # ------------------------------------------------------------------ #
    def _listing(self, directory: str,
                 key: Optional[str] = None) -> dict[str, tuple[str, int, int]]:
        """normcase(name) -> (full path, size or -1 for folders, mtime_ns)."""
        key = key or norm_key(directory)
        cached = self._listings.get(key)
        if cached is not None:
            return cached
        listing: dict[str, tuple[str, int, int]] = {}
        try:
            with os.scandir(long_path(directory)) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        size = st.st_size if e.is_file(follow_symlinks=False) else -1
                        mtime = st.st_mtime_ns
                    except OSError:
                        size, mtime = -1, 0
                    listing[_ncase(e.name)] = (os.path.join(directory, e.name),
                                                        size, mtime)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.debug("listing %s failed: %s", directory, exc)
        self._listings[key] = listing
        return listing

    def _by_size(self, dkey: str,
                 listing: dict[str, tuple[str, int, int]]) -> dict[int, list[tuple[str, int, int]]]:
        idx = self._size_index.get(dkey)
        if idx is None:
            idx = defaultdict(list)
            for rec in listing.values():
                if rec[1] >= 0:
                    idx[rec[1]].append(rec)
            self._size_index[dkey] = idx
        return idx

    def _dest_by_quick(self, dkey: str, listing: dict[str, tuple[str, int, int]],
                       size: int) -> dict[str, list[tuple[str, int, int]]]:
        """Destination files of exactly ``size`` bytes, grouped by quick hash.
        Only files whose size matches something we place are ever hashed."""
        key = (dkey, size)
        idx = self._quick_index.get(key)
        if idx is None:
            idx = defaultdict(list)
            for rec in self._by_size(dkey, listing).get(size, ()):
                q, _ = self._hashes_for(*rec, full=False)
                if q is not None:
                    idx[q].append(rec)
            self._quick_index[key] = idx
        return idx

    def _hashes_for(self, path: str, size: int, mtime: int,
                    full: bool) -> tuple[Optional[str], Optional[str]]:
        """Cached (quick, full) hashes keyed by (path, size, mtime) - no extra stat()."""
        key = (os.path.normcase(path), size, mtime)
        quick, fullh = self._hashes.get(key, (None, None))
        try:
            if quick is None:
                quick = quick_hash(path, size)
            if full and fullh is None:
                fullh = full_hash(path) if size > config.QUICK_HASH_BYTES * 2 else quick
        except OSError as exc:
            log.debug("hash failed for %s: %s", path, exc)
            return None, None
        self._hashes[key] = (quick, fullh)
        return quick, fullh

    def _full_equal(self, a: tuple[str, int, int], b: tuple[str, int, int]) -> bool:
        if a[1] <= config.QUICK_HASH_BYTES * 2:
            return True               # the quick hash already covered the whole file
        _, fa = self._hashes_for(*a, full=True)
        _, fb = self._hashes_for(*b, full=True)
        return fa is not None and fa == fb

    def same_content(self, a: str, b: str) -> bool:
        """Public helper: compare two files on disk by size + hashes."""
        try:
            sa, sb = os.stat(long_path(a)), os.stat(long_path(b))
        except OSError:
            return False
        if sa.st_size != sb.st_size:
            return False
        ra, rb = (a, sa.st_size, sa.st_mtime_ns), (b, sb.st_size, sb.st_mtime_ns)
        qa, _ = self._hashes_for(*ra, full=False)
        qb, _ = self._hashes_for(*rb, full=False)
        return qa is not None and qa == qb and self._full_equal(ra, rb)

    # ------------------------------------------------------------------ #
    def resolve(self, entries: Iterable[PlanEntry],
                cancel: Optional[threading.Event] = None) -> PlanStats:
        """Assign final destination paths to checked entries.

        Linear in the number of entries: target folders are cached per
        (category, subfolder), collision suffixes continue from the last one used
        for the same name, and duplicates are found size first: a file is hashed
        only when another file of exactly the same size exists (in the target
        folder or earlier in this batch), and each file is hashed at most once.
        """
        stats = PlanStats()
        ordered = sorted(entries, key=lambda e: (_CAT_ORDER.get(e.category, 99),
                                                 e.item.rel_dir.lower(), e.item.name.lower(),
                                                 e.id))
        preserve = self.settings.preserve_structure
        skip_dups = self.settings.skip_duplicates
        dirs: dict[tuple[str, str], tuple[str, str, dict]] = {}
        claimed: dict[str, set[str]] = defaultdict(set)
        next_suffix: dict[tuple[str, str], int] = {}
        # earlier files of this batch: unhashed by size, and hashed by (size, quick)
        batch_unhashed: dict[int, list[tuple[str, int, int]]] = defaultdict(list)
        batch: dict[tuple[int, str], list[tuple[str, int, int]]] = defaultdict(list)
        batch_sizes: set[int] = set()

        for n, entry in enumerate(ordered):
            if cancel is not None and not n % 256 and cancel.is_set():
                break                       # caller discards the partial plan
            entry.dest_path = None
            entry.renamed = False
            entry.duplicate_of = None
            if not entry.checked:
                continue
            item = entry.item
            dir_key = (entry.category, item.rel_dir if preserve else "")
            cached = dirs.get(dir_key)
            if cached is None:
                tdir = self.target_dir(entry)
                dkey = norm_key(tdir)
                cached = dirs[dir_key] = (tdir, dkey, self._listing(tdir, dkey))
            tdir, dkey, listing = cached

            if skip_dups:
                rec = (item.path, item.size, item.mtime_ns)
                size = item.size
                in_dest = size in self._by_size(dkey, listing)
                if not in_dest and size not in batch_sizes:
                    batch_unhashed[size].append(rec)      # unique size so far: no I/O
                    batch_sizes.add(size)
                else:
                    quick, _ = self._hashes_for(*rec, full=False)
                    dup = None
                    if quick is not None:
                        # hash the earlier same-size batch files now (once each)
                        for other in batch_unhashed.pop(size, ()):
                            oq, _ = self._hashes_for(*other, full=False)
                            if oq is not None:
                                batch[(size, oq)].append(other)
                        candidates = []
                        if in_dest:
                            candidates += self._dest_by_quick(dkey, listing, size).get(quick, [])
                        candidates += batch.get((size, quick), [])
                        for other in candidates:
                            if self._full_equal(rec, other):
                                dup = other[0]
                                break
                    if dup is not None:
                        entry.duplicate_of = dup
                        stats.duplicates += 1
                        continue
                    batch_sizes.add(size)
                    if quick is not None:
                        batch[(size, quick)].append(rec)

            taken = claimed[dkey]
            name = item.name
            base_key = _ncase(name)
            if base_key in listing or base_key in taken:
                n = next_suffix.get((dkey, base_key), 1)
                while True:
                    name = suffixed_name(item.name, n)
                    k = _ncase(name)
                    if k not in listing and k not in taken:
                        break
                    n += 1
                next_suffix[(dkey, base_key)] = n + 1
                entry.renamed = True
                stats.conflicts += 1
            taken.add(_ncase(name))
            entry.dest_path = os.path.join(tdir, name)
        return stats
