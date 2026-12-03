"""History of runs, with "Undo" for the latest undoable run only."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import customtkinter as ctk

from core.history import HistoryStore
from core.models import RunRecord
from core.utils import format_size
from ui import theme
from ui.widgets.dialogs import Dialog

STATUS_STYLE = {
    "completed": ("Completed", theme.SUCCESS),
    "cancelled": ("Cancelled", theme.AMBER),
    "interrupted": ("Interrupted", theme.DANGER),
    "undone": ("Undone", "#6B7280"),
    "in_progress": ("Running", theme.ACCENT),
}


def _when(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d %b %Y, %H:%M")
    except ValueError:
        return iso


class HistoryDialog(Dialog):
    """Result: the RunRecord to undo, or None."""

    def __init__(self, master, history: HistoryStore, busy: bool = False) -> None:
        super().__init__(master, "History", width=760, height=520, resizable=True)
        self.minsize(620, 380)
        runs = history.list_runs()
        latest = history.latest_undoable()
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=16)
        heading = ctk.CTkLabel(body, text="Past runs", font=theme.font(18, "bold"), anchor="w")
        heading.pack(fill="x")
        ctk.CTkLabel(body, text="Only the most recent run that has not been undone can be "
                                "undone, so undo always happens in reverse order.",
                     font=theme.font(12), text_color=theme.TEXT_MUTED, anchor="w").pack(fill="x")
        scroll = ctk.CTkScrollableFrame(body, fg_color="transparent")
        scroll.pack(fill="both", expand=True, pady=(10, 0))
        scroll.columnconfigure(0, weight=1)
        if not runs:
            ctk.CTkLabel(scroll, text="No runs yet. After you apply a plan it appears here.",
                         font=theme.font(13), text_color=theme.TEXT_MUTED).pack(pady=40)
        for run in runs:
            self._row(scroll, run, latest is not None and run.run_id == latest.run_id and not busy)
        foot = ctk.CTkFrame(body, fg_color="transparent")
        # bottom-anchored ahead of the list, so a short screen never hides Close
        foot.pack(fill="x", pady=(12, 0), side="bottom", before=heading)
        theme.neutral_button(foot, "Close", self.cancel, width=100, height=34).pack(side="right")

    def _row(self, parent, run: RunRecord, can_undo: bool) -> None:
        card = ctk.CTkFrame(parent, fg_color=theme.SURFACE, corner_radius=theme.RADIUS)
        card.pack(fill="x", pady=4)
        card.columnconfigure(1, weight=1)
        label, color = STATUS_STYLE.get(run.status, (run.status, "#6B7280"))
        ctk.CTkLabel(card, text=f" {label} ", fg_color=color, text_color="white",
                     corner_radius=8, font=theme.font(11, "bold"), height=22).grid(
            row=0, column=0, padx=12, pady=(10, 0), sticky="w")
        verb = "Moved" if run.mode == "move" else "Copied"
        ctk.CTkLabel(card, text=f"{verb} {run.file_count:,} files · "
                                f"{format_size(run.total_bytes)} · {_when(run.started)}",
                     font=theme.font(13, "bold"), anchor="w").grid(row=0, column=1, sticky="w",
                                                                   pady=(10, 0))
        detail = f"{run.source_root}  →  {run.dest_root}"
        if run.error_count:
            detail += f"\n{run.error_count:,} files skipped or failed"
        if run.undo_summary:
            detail += f"\nUndo: {run.undo_summary}"
        ctk.CTkLabel(card, text=detail, font=theme.font(12), text_color=theme.TEXT_MUTED,
                     anchor="w", justify="left", wraplength=520).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=12, pady=(2, 10))
        if can_undo:
            ctk.CTkButton(card, text="Undo this run", width=120, height=32,
                          fg_color=theme.DANGER, hover_color=theme.DANGER_HOVER,
                          corner_radius=theme.RADIUS,
                          command=lambda: self.close(run)).grid(row=0, column=2, rowspan=2,
                                                                padx=12)


def open_history(master, history: HistoryStore, busy: bool = False) -> Optional[RunRecord]:
    return HistoryDialog(master, history, busy).show()
