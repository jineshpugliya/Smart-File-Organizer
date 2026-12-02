"""Plain data classes shared by every core module."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class FileItem:
    """A file found by the scanner. Paths are plain (no ``\\\\?\\`` prefix)."""

    path: str
    rel_dir: str            # directory relative to the source root ("" = root)
    name: str
    ext: str                # lowercase, without the dot ("" if none)
    size: int
    mtime_ns: int

    @property
    def folder(self) -> str:
        return os.path.dirname(self.path)


@dataclass
class ImageAnalysis:
    """Result of the photo content classifier."""

    score: Optional[float]                  # notes_score in [0, 1]; None if not analysed
    reason: str
    error: Optional[str] = None             # set when the image could not be read
    ocr_used: bool = False
    evidence: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImageAnalysis":
        return cls(score=data.get("score"), reason=data.get("reason", ""),
                   error=data.get("error"), ocr_used=bool(data.get("ocr_used")),
                   evidence=dict(data.get("evidence") or {}))


@dataclass
class PlanEntry:
    """One file in the reviewable plan."""

    id: int
    item: FileItem
    category: str                            # current category key
    auto_category: str                       # what the classifier decided
    analysis: Optional[ImageAnalysis] = None
    checked: bool = True
    overridden: bool = False                 # user changed the category manually
    dest_path: Optional[str] = None          # resolved final path (checked entries)
    renamed: bool = False                    # a collision suffix was applied
    duplicate_of: Optional[str] = None       # existing identical file (skip duplicates)

    @property
    def will_run(self) -> bool:
        return self.checked and self.duplicate_of is None and self.dest_path is not None


@dataclass
class RunEntry:
    original_path: str
    new_path: str
    action: str                 # "copy" | "move"
    size: int
    category: str
    done: bool = False
    mtime_ns: int = 0           # mtime of the new file after the operation
    file_id: int = 0            # NTFS file index of the new file (identity check on undo)
    temp_path: str = ""         # the .sfo-partial temp file used while copying

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunRecord:
    run_id: str
    mode: str
    source_root: str
    dest_root: str
    status: str = "in_progress"   # in_progress|completed|cancelled|interrupted|undone
    started: str = ""
    finished: str = ""
    created_dirs: list[str] = field(default_factory=list)
    entries: list[RunEntry] = field(default_factory=list)
    pending: list[RunEntry] = field(default_factory=list)   # begun but not confirmed
    markers: list[str] = field(default_factory=list)        # .sfo-destination files we wrote
    file_count: int = 0
    total_bytes: int = 0
    error_count: int = 0
    undo_summary: str = ""

    @property
    def undoable(self) -> bool:
        return self.status in ("completed", "cancelled", "interrupted")

    def meta(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "mode": self.mode, "source_root": self.source_root,
            "dest_root": self.dest_root, "status": self.status, "started": self.started,
            "finished": self.finished, "created_dirs": list(self.created_dirs),
            "file_count": self.file_count, "total_bytes": self.total_bytes,
            "error_count": self.error_count, "undo_summary": self.undo_summary,
        }

    @classmethod
    def from_meta(cls, data: dict[str, Any]) -> "RunRecord":
        return cls(
            run_id=data["run_id"], mode=data.get("mode", "copy"),
            source_root=data.get("source_root", ""), dest_root=data.get("dest_root", ""),
            status=data.get("status", "completed"), started=data.get("started", ""),
            finished=data.get("finished", ""),
            created_dirs=list(data.get("created_dirs") or []),
            file_count=int(data.get("file_count") or 0),
            total_bytes=int(data.get("total_bytes") or 0),
            error_count=int(data.get("error_count") or 0),
            undo_summary=data.get("undo_summary", ""),
        )


@dataclass
class FileError:
    path: str
    message: str


@dataclass
class ExecutionResult:
    run_id: str
    status: str
    done: int = 0
    skipped: int = 0
    bytes_done: int = 0
    renamed_at_write: int = 0
    errors: list[FileError] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class UndoResult:
    restored: int = 0
    skipped: int = 0
    failed: int = 0
    renamed: int = 0
    removed_dirs: int = 0
    messages: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.restored} restored", f"{self.skipped} skipped", f"{self.failed} failed"]
        if self.renamed:
            parts.append(f"{self.renamed} restored with a new name")
        return ", ".join(parts)
