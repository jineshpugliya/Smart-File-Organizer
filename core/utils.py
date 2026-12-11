"""Path safety, hashing, formatting, atomic writes and logging setup."""

from __future__ import annotations

import hashlib
import json
import logging
import logging.handlers
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from . import config

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
_LONG_PREFIX = "\\\\?\\"
_UNC_LONG_PREFIX = "\\\\?\\UNC\\"


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #

def long_path(path: str) -> str:
    """Return a path usable beyond MAX_PATH on Windows (``\\\\?\\`` prefix).

    Paths are made absolute and normalised first, because the prefix disables
    Windows' own normalisation. On other systems the path is returned unchanged.
    """
    if not IS_WINDOWS or not path:
        return path
    if path.startswith(_LONG_PREFIX):
        return path
    path = _absolute(path)
    if path.startswith("\\\\"):
        return _UNC_LONG_PREFIX + path[2:]
    return _LONG_PREFIX + path


def _absolute(path: str) -> str:
    """Absolute, normalised path that keeps trailing dots/spaces in names.

    ``os.path.abspath`` goes through GetFullPathNameW, which silently strips them
    ("notes.txt " -> "notes.txt"), so a file with such a name would be confused
    with its sibling. Already-absolute paths are only normalised.
    """
    # "\Data" counts as absolute on Python 3.11 but has no drive: let abspath add
    # the current drive, or keys and \\?\ paths would come out without one.
    if os.path.isabs(path) and (not IS_WINDOWS or os.path.splitdrive(path)[0]):
        return os.path.normpath(path)
    return os.path.abspath(path)


def clean_folder_input(path: str) -> str:
    """Normalise a folder path typed or pasted by the user ("" stays "").

    Strips quotes/whitespace, turns a bare drive ("D:", which Windows reads as that
    drive's *current directory*) into its root, and normalises absolute paths
    without stripping trailing dots/spaces. Relative paths are returned as typed
    so validation can reject them.
    """
    path = path.strip().strip('"').strip()
    if not path:
        return ""
    if IS_WINDOWS and len(path) == 2 and path[1] == ":" and path[0].isalpha():
        path += os.sep
    return _absolute(path) if os.path.isabs(path) else path


def absolute_path(path: str) -> str:
    """Public form of :func:`_absolute`: use instead of ``os.path.abspath`` for any
    user folder, so "Photos." or "Notes " is never turned into a different folder."""
    return _absolute(path)


def plain_path(path: str) -> str:
    """Strip a ``\\\\?\\`` prefix for display and storage."""
    if path.startswith(_UNC_LONG_PREFIX):
        return "\\\\" + path[len(_UNC_LONG_PREFIX):]
    if path.startswith(_LONG_PREFIX):
        return path[len(_LONG_PREFIX):]
    return path


def norm_key(path: str) -> str:
    """Case-insensitive (on Windows), normalised key for comparing paths."""
    return os.path.normcase(_absolute(plain_path(path)))


def is_within(child: str, parent: str) -> bool:
    """True if ``child`` equals ``parent`` or lies inside it."""
    c, p = norm_key(child), norm_key(parent)
    if c == p:
        return True
    return c.startswith(p.rstrip(os.sep) + os.sep)


def split_ext(name: str) -> tuple[str, str]:
    """Split a file name into stem and (possibly compound) extension.

    ``archive.tar.gz`` -> (``archive``, ``.tar.gz``); ``.env`` -> (``.env``, ``""``).
    """
    lower = name.lower()
    for compound in config.COMPOUND_EXTENSIONS:
        if lower.endswith(compound) and len(name) > len(compound):
            return name[: -len(compound)], name[-len(compound):]
    stem, ext = os.path.splitext(name)
    return stem, ext


def suffixed_name(name: str, n: int) -> str:
    stem, ext = split_ext(name)
    return f"{stem}_{n}{ext}"


def file_ext(name: str) -> str:
    return os.path.splitext(name)[1].lower().lstrip(".")


def resource_path(relative: str) -> Path:
    """Resolve a bundled resource both from source and inside a PyInstaller build."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / relative


# --------------------------------------------------------------------------- #
# Hashing
# --------------------------------------------------------------------------- #

def quick_hash(path: str, size: Optional[int] = None) -> str:
    """Hash of size + first and last 64 KB. Cheap pre-filter for duplicates.

    Files up to 128 KB are hashed completely, so for them the quick hash is exact
    (the planner relies on this and skips the full hash for small files).
    """
    if size is None:
        size = os.stat(long_path(path)).st_size
    q = config.QUICK_HASH_BYTES
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    with open(long_path(path), "rb") as fh:
        if size <= q * 2:
            h.update(fh.read())
        else:
            h.update(fh.read(q))
            fh.seek(-q, os.SEEK_END)
            h.update(fh.read(q))
    return h.hexdigest()


def same_file_content(a: str, b: str) -> bool:
    """Byte-for-byte equality via size + full hash (used before deleting a copy)."""
    try:
        if os.stat(long_path(a)).st_size != os.stat(long_path(b)).st_size:
            return False
        return full_hash(a) == full_hash(b)
    except OSError:
        return False


def full_hash(path: str) -> str:
    h = hashlib.blake2b(digest_size=32)
    with open(long_path(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(config.COPY_CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- #
# Formatting
# --------------------------------------------------------------------------- #

def format_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024 or unit == "TB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def format_mtime(mtime_ns: int, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Format a file timestamp without ever raising.

    On Windows ``datetime.fromtimestamp`` rejects times before 1970 (OSError 22),
    and corrupt timestamps can overflow; such files must still be listed.
    """
    try:
        return datetime.fromtimestamp(mtime_ns / 1e9).strftime(fmt)
    except (OSError, OverflowError, ValueError):
        pass
    try:   # pre-1970: count from the epoch ourselves (shown as UTC)
        return (datetime(1970, 1, 1) + timedelta(microseconds=mtime_ns // 1000)).strftime(fmt)
    except (OverflowError, ValueError):
        return "—"


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #

def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON to a temp file in the same folder, fsync, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            # ASCII escapes: NTFS allows unpaired surrogates in names, which
            # cannot be encoded as UTF-8 and would otherwise abort the write.
            json.dump(data, fh, ensure_ascii=True, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)      # our own metadata file: replacing is intended
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        log.warning("Could not read %s (%s); using defaults", path, exc)
        try:
            backup = path.with_suffix(path.suffix + ".corrupt")
            os.replace(path, backup)
        except OSError:
            pass
        return default


def free_space(path: str) -> Optional[int]:
    """Free bytes on the volume holding ``path`` (walks up to an existing parent)."""
    probe = _absolute(path)
    while probe and not os.path.exists(long_path(probe)):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        import shutil
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def volume_of(path: str) -> str:
    drive, _ = os.path.splitdrive(_absolute(path))
    return drive.lower()


def is_writable_dir(path: str) -> bool:
    """Create and delete a temp file in ``path`` (works beyond MAX_PATH)."""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".sfo-write-test-", dir=long_path(path))
        os.close(fd)
        os.remove(tmp)
        return True
    except OSError:
        return False


def file_attributes(st: os.stat_result) -> int:
    return int(getattr(st, "st_file_attributes", 0) or 0)


def describe_os_error(exc: BaseException) -> str:
    """Turn an OSError into a short, user-friendly message."""
    cause = exc.__cause__
    if getattr(exc, "winerror", None) is None and isinstance(cause, OSError):
        exc = cause                      # wrapper exceptions: describe the real failure
    winerror = getattr(exc, "winerror", None)
    if isinstance(exc, FileNotFoundError):
        return "File not found (it may have been moved or deleted)"
    if isinstance(exc, FileExistsError):
        return "A file with that name already exists"
    if winerror == 32 or winerror == 33:
        return "File is in use by another program"
    if isinstance(exc, PermissionError) or winerror == 5:
        return "Permission denied (file may be read-only or in use)"
    if winerror == 206 or getattr(exc, "errno", None) == 36:
        return "Path is too long"
    if winerror == 112 or getattr(exc, "errno", None) == 28:
        return "Not enough disk space"
    return str(exc) or exc.__class__.__name__


# --------------------------------------------------------------------------- #
# Shell helpers (no GUI toolkit involved)
# --------------------------------------------------------------------------- #

def open_folder(path: str) -> None:
    if IS_WINDOWS:
        os.startfile(plain_path(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def reveal_file(path: str) -> None:
    """Open Explorer with the file selected (falls back to opening its folder)."""
    path = plain_path(path)
    full = long_path(path)          # plain checks report False beyond 260 characters
    if IS_WINDOWS and len(path) < 260 and os.path.exists(full):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        # explorer /select can't take \\?\ paths. Open the folder instead, never the
        # file itself (os.startfile on a file would launch its program).
        open_folder(path if os.path.isdir(full) else os.path.dirname(path))


def no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #

def setup_logging(level: int = logging.INFO) -> Path:
    log_dir = config.app_data_dir()
    log_file = log_dir / "app.log"
    root = logging.getLogger()
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        return log_file
    root.setLevel(level)
    # backslashreplace: a file name with an unpaired surrogate (legal on NTFS) is
    # logged as \udc80 instead of the whole line being dropped.
    handler = logging.handlers.RotatingFileHandler(log_file, maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8",
                                                   errors="backslashreplace")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(threadName)s %(name)s: %(message)s"))
    root.addHandler(handler)
    if sys.stderr is not None and not getattr(sys, "frozen", False):
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(console)
    return log_file
