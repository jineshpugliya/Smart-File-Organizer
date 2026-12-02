"""User settings and the reusable ignore list, persisted in ``settings.json``."""

from __future__ import annotations

import fnmatch
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from . import config
from .utils import atomic_write_json, norm_key, read_json

log = logging.getLogger(__name__)


@dataclass
class IgnoreList:
    """Reusable exclusions applied at scan time."""

    extensions: list[str] = field(default_factory=list)   # "txt", "log" (no dot)
    folders: list[str] = field(default_factory=list)      # folder names or absolute paths
    patterns: list[str] = field(default_factory=list)     # file-name globs, e.g. "*.bak"

    def normalised(self) -> "IgnoreList":
        def clean(items: list[str]) -> list[str]:
            out: list[str] = []
            for raw in items:
                s = str(raw).strip()
                if s and s not in out:
                    out.append(s)
            return out
        return IgnoreList(
            extensions=clean([e.lower().lstrip(".").lstrip("*.") for e in self.extensions]),
            folders=clean(self.folders),
            patterns=clean(self.patterns),
        )

    def matches_file(self, name: str, ext: str) -> bool:
        if ext and ext in self._ext_set():
            return True
        lower = name.lower()
        return any(fnmatch.fnmatch(lower, p.lower()) for p in self.patterns)

    def matches_folder(self, name: str, path: str) -> bool:
        lname = name.lower()
        key = norm_key(path)
        for f in self.folders:
            if os.sep in f or "/" in f or ":" in f:
                if norm_key(f) == key:
                    return True
            elif f.lower() == lname:
                return True
        return False

    def _ext_set(self) -> set[str]:
        return {e.lower() for e in self.extensions}

    @property
    def is_empty(self) -> bool:
        return not (self.extensions or self.folders or self.patterns)


@dataclass
class Settings:
    source: str = ""
    dest: str = ""
    include_subfolders: bool = True
    mode: str = "copy"
    theme: str = "System"
    threshold: float = config.DEFAULT_THRESHOLD
    ocr_engine: str = "tesseract"
    tesseract_path: str = ""
    organize_others: bool = False
    optional_categories: dict[str, bool] = field(
        default_factory=lambda: {c.key: False for c in config.OPTIONAL_CATEGORIES})
    preserve_structure: bool = False
    skip_hidden: bool = True
    skip_duplicates: bool = False
    history_limit: int = config.DEFAULT_HISTORY_LIMIT
    ignore: IgnoreList = field(default_factory=IgnoreList)
    tesseract_notice_shown: bool = False
    window_geometry: str = ""

    # ------------------------------------------------------------------ #
    def category_enabled(self, key: str) -> bool:
        cat = config.CATEGORY_BY_KEY[key]
        if cat.optional:
            return bool(self.optional_categories.get(key, False))
        return True

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "Settings":
        """Build settings from untrusted JSON: every field is type-checked and an
        invalid value falls back to its default (a hand-edited or corrupted
        settings.json must never crash the app or flip a safety option)."""
        s = cls()
        if not isinstance(data, dict):
            return s
        defaults = cls()
        for f in fields(cls):
            if f.name not in data:
                continue
            raw = data[f.name]
            default = getattr(defaults, f.name)
            try:
                if f.name == "ignore":
                    value = _parse_ignore(raw)
                elif f.name == "optional_categories":
                    value = dict(default)
                    if isinstance(raw, dict):
                        for k, v in raw.items():
                            b = _parse_bool(v)
                            if k in value and b is not None:
                                value[k] = b
                elif isinstance(default, bool):
                    value = _parse_bool(raw)
                elif isinstance(default, int):
                    value = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
                elif isinstance(default, float):
                    value = (float(raw) if isinstance(raw, (int, float))
                             and not isinstance(raw, bool) else None)
                elif isinstance(default, str):
                    value = raw if isinstance(raw, str) else None
                else:
                    value = None
            except Exception:  # noqa: BLE001 - untrusted input
                value = None
            if value is None:
                log.warning("Ignoring invalid setting %s=%r", f.name, raw)
                continue
            setattr(s, f.name, value)
        s.validate()
        return s

    def validate(self) -> None:
        defaults = Settings()
        if self.mode not in config.MODES:
            self.mode = defaults.mode
        if self.theme not in config.THEMES:
            self.theme = defaults.theme
        if self.ocr_engine not in config.OCR_ENGINES:
            self.ocr_engine = defaults.ocr_engine
        try:
            self.threshold = min(0.9, max(0.1, float(self.threshold)))
        except (TypeError, ValueError):
            self.threshold = defaults.threshold
        if isinstance(self.history_limit, bool):
            self.history_limit = defaults.history_limit
        try:
            self.history_limit = min(200, max(1, int(self.history_limit)))
        except (TypeError, ValueError):
            self.history_limit = defaults.history_limit
        for attr in ("include_subfolders", "organize_others", "preserve_structure",
                     "skip_hidden", "skip_duplicates", "tesseract_notice_shown"):
            setattr(self, attr, bool(getattr(self, attr)))
        self.ignore = self.ignore.normalised()


def _parse_bool(value: Any) -> Optional[bool]:
    """Strict: True/False, 0/1 or "true"/"false"; anything else is invalid (None)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
        return value.strip().lower() in ("true", "1")
    return None


def _parse_ignore(value: Any) -> Optional[IgnoreList]:
    if not isinstance(value, dict):
        return None
    out = IgnoreList()
    for key in ("extensions", "folders", "patterns"):
        items = value.get(key, [])
        if not isinstance(items, list):
            continue                                  # e.g. "txt" instead of ["txt"]
        setattr(out, key, [i for i in items if isinstance(i, str)])
    return out


class SettingsStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (config.app_data_dir() / "settings.json")

    def load(self) -> Settings:
        try:
            return Settings.from_dict(read_json(self.path, {}))
        except Exception:  # noqa: BLE001 - never fail to start because of settings
            log.exception("settings.json could not be loaded; using defaults")
            return Settings()

    def save(self, settings: Settings) -> None:
        try:
            settings.validate()
            atomic_write_json(self.path, settings.to_dict())
        except OSError as exc:
            log.error("Could not save settings: %s", exc)
