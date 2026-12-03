"""Low-level file operations that can never overwrite an existing file.

* Same-volume move: ``os.rename`` (raises ``FileExistsError`` on Windows).
* Copy: chunked write to an exclusively created ``.sfo-partial`` temp file,
  ``copystat``, then ``os.rename`` into place.
* Cross-volume move: copy as above, verify size, then delete the original.

``os.replace``, ``shutil.move`` and ``shutil.copy2`` are deliberately not used on
final paths because they can silently replace an existing file.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import stat
import threading
from typing import Callable, Optional

from . import config
from .utils import long_path, suffixed_name

log = logging.getLogger(__name__)

ChunkFn = Callable[[int], None]
PARTIAL_SUFFIX = ".sfo-partial"


class Cancelled(Exception):
    """Raised when the user cancelled during a chunked copy."""


class SourceDeleteFailed(OSError):
    """Cross-volume move: the copy succeeded but the original could not be deleted."""


def exists(path: str) -> bool:
    return os.path.lexists(long_path(path))


def is_cross_device(exc: OSError) -> bool:
    return getattr(exc, "winerror", None) == 17 or exc.errno == errno.EXDEV


def next_free_path(path: str, start: int = 1) -> str:
    """``path`` if free, else ``name_1.ext``, ``name_2.ext``... (case-insensitive FS)."""
    if not exists(path):
        return path
    folder, name = os.path.split(path)
    n = start
    while True:
        cand = os.path.join(folder, suffixed_name(name, n))
        if not exists(cand):
            return cand
        n += 1
        if n > 100_000:
            raise FileExistsError(f"No free name for {path}")


def temp_path_for(dst: str) -> str:
    """A free ``.sfo-partial`` name next to ``dst`` (recorded in the journal)."""
    tmp = dst + PARTIAL_SUFFIX
    folder, name = os.path.split(tmp)
    if len(name) > 255:
        # NTFS names stop at 255 characters, so a 244+ character file name has no
        # room for the suffix: use a short name derived from it instead.
        import hashlib
        digest = hashlib.blake2b(os.path.basename(dst).encode("utf-8", "surrogatepass"),
                                 digest_size=8).hexdigest()
        tmp = os.path.join(folder, f".sfo-{digest}{PARTIAL_SUFFIX}")
    if exists(tmp):
        tmp = next_free_path(tmp)
    return tmp


def copy_exclusive(src: str, dst: str, cancel: Optional[threading.Event] = None,
                   on_chunk: Optional[ChunkFn] = None, tmp: Optional[str] = None,
                   durable: bool = False) -> None:
    """Copy ``src`` to ``dst`` without ever overwriting.

    Raises ``FileExistsError`` if ``dst`` exists (before or at the final rename),
    :class:`Cancelled` if cancelled. The temp file is removed on failure, but only
    if this call created it. ``durable`` fsyncs the data before the rename; it is
    used when the original is about to be deleted (cross-volume move).
    """
    if exists(dst):
        raise FileExistsError(errno.EEXIST, "Destination exists", dst)
    tmp = tmp or temp_path_for(dst)
    src_l, tmp_l, dst_l = long_path(src), long_path(tmp), long_path(dst)
    expected = os.stat(src_l).st_size
    written = 0
    created = False
    try:
        with open(src_l, "rb") as fin:
            with open(tmp_l, "xb") as fout:      # FileExistsError: not ours, untouched
                created = True
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    chunk = fin.read(config.COPY_CHUNK_SIZE)
                    if not chunk:
                        break
                    fout.write(chunk)
                    written += len(chunk)
                    if on_chunk is not None:
                        on_chunk(len(chunk))
                if durable:
                    fout.flush()
                    os.fsync(fout.fileno())
        if written != expected or os.stat(tmp_l).st_size != expected:
            raise OSError(errno.EIO, f"Size mismatch after copy ({written} of {expected} bytes)")
        try:
            shutil.copystat(src_l, tmp_l)
        except OSError as exc:      # timestamps are nice-to-have, not fatal
            log.debug("copystat failed for %s: %s", dst, exc)
        os.rename(tmp_l, dst_l)     # FileExistsError if dst appeared meanwhile
    except BaseException:
        if created:
            _force_remove(tmp_l)
        raise


def move_file(src: str, dst: str, cancel: Optional[threading.Event] = None,
              on_chunk: Optional[ChunkFn] = None, tmp: Optional[str] = None,
              force_delete_source: bool = False) -> str:
    """Move without overwriting. Returns ``"renamed"`` or ``"copied"`` (cross-volume).

    Cross-volume: the copy is fsynced and size-verified before the original is
    deleted. If the delete fails, :class:`SourceDeleteFailed` is raised and both
    files exist. ``force_delete_source`` clears a read-only flag first (used by
    undo, where the source is a file this app placed).
    """
    if exists(dst):
        raise FileExistsError(errno.EEXIST, "Destination exists", dst)
    try:
        os.rename(long_path(src), long_path(dst))
        return "renamed"
    except OSError as exc:
        if isinstance(exc, FileExistsError) or not is_cross_device(exc):
            raise
    copy_exclusive(src, dst, cancel, on_chunk, tmp=tmp, durable=True)
    try:
        if force_delete_source:
            _force_remove(long_path(src), raise_errors=True)
        else:
            os.remove(long_path(src))
    except OSError as exc:
        raise SourceDeleteFailed(exc.errno or errno.EACCES, str(exc), src) from exc
    return "copied"


def remove_own_file(path: str) -> None:
    """Delete a file this app created (clears the read-only flag copied by copystat)."""
    _force_remove(long_path(path), raise_errors=True)


def _force_remove(path_l: str, raise_errors: bool = False) -> None:
    try:
        os.remove(path_l)
    except FileNotFoundError:
        return
    except PermissionError:
        try:
            os.chmod(path_l, stat.S_IWRITE | stat.S_IREAD)
            os.remove(path_l)
        except OSError:
            if raise_errors:
                raise
    except OSError:
        if raise_errors:
            raise
