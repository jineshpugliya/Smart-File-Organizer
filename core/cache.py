"""SQLite cache for image analysis results, keyed by (path, size, mtime, version)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from . import config
from .models import ImageAnalysis
from .utils import norm_key

log = logging.getLogger(__name__)


class AnalysisCache:
    """Thread-safe, persistent cache. Failures degrade to "no cache", never crash."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (config.app_data_dir() / "analysis_cache.sqlite3")
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._pending = 0
        try:
            self._conn = sqlite3.connect(str(self.path), check_same_thread=False,
                                         timeout=5)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS analysis ("
                " path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,"
                " version INTEGER NOT NULL, ocr INTEGER NOT NULL, data TEXT NOT NULL,"
                " PRIMARY KEY (path, size, mtime_ns, version, ocr))")
            self._conn.commit()
        except sqlite3.Error as exc:
            log.warning("Analysis cache disabled: %s", exc)
            self._conn = None

    @staticmethod
    def _key(path: str) -> str:
        """Cache key that SQLite can store. NTFS allows unpaired surrogates in names,
        which SQLite's UTF-8 encoding rejects: escape those (others are unchanged)."""
        key = norm_key(path)
        try:
            key.encode("utf-8")
            return key
        except UnicodeEncodeError:
            return key.encode("utf-8", "surrogatepass").decode("utf-8", "backslashreplace")

    def get(self, path: str, size: int, mtime_ns: int, ocr_mode: int) -> Optional[ImageAnalysis]:
        if self._conn is None:
            return None
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT data FROM analysis WHERE path=? AND size=? AND mtime_ns=?"
                    " AND version=? AND ocr=?",
                    (self._key(path), size, mtime_ns, config.ANALYZER_VERSION, ocr_mode),
                ).fetchone()
            except (sqlite3.Error, ValueError) as exc:     # the cache is optional
                log.debug("cache get failed: %s", exc)
                return None
        if not row:
            return None
        try:
            return ImageAnalysis.from_dict(json.loads(row[0]))
        except (ValueError, TypeError):
            return None

    def put(self, path: str, size: int, mtime_ns: int, ocr_mode: int,
            analysis: ImageAnalysis) -> None:
        if self._conn is None:
            return
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO analysis VALUES (?,?,?,?,?,?)",
                    (self._key(path), size, mtime_ns, config.ANALYZER_VERSION, ocr_mode,
                     json.dumps(analysis.to_dict())))
                self._pending += 1
                if self._pending >= 50:
                    self._conn.commit()
                    self._pending = 0
            except (sqlite3.Error, ValueError) as exc:     # the cache is optional
                log.debug("cache put failed: %s", exc)

    def flush(self) -> None:
        if self._conn is None:
            return
        with self._lock:
            try:
                self._conn.commit()
                self._pending = 0
            except sqlite3.Error:
                pass

    def clear(self) -> None:
        if self._conn is None:
            return
        with self._lock:
            try:
                self._conn.execute("DELETE FROM analysis")
                self._conn.commit()
            except sqlite3.Error as exc:
                log.warning("cache clear failed: %s", exc)

    def close(self) -> None:
        self.flush()
        if self._conn is not None:
            with self._lock:
                self._conn.close()
                self._conn = None
