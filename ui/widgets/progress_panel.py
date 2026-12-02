"""Footer progress bar with status text, ETA and a Cancel button."""

from __future__ import annotations

from typing import Callable, Optional

import customtkinter as ctk

from ui import theme
from ui.widgets.tooltip import ToolTip


class ProgressPanel(ctk.CTkFrame):
    def __init__(self, master, on_cancel: Callable[[], None], **kw) -> None:
        super().__init__(master, fg_color="transparent", **kw)
        self.columnconfigure(0, weight=1)
        self.bar = ctk.CTkProgressBar(self, height=10, corner_radius=5,
                                      progress_color=theme.ACCENT)
        self.bar.grid(row=0, column=0, sticky="ew", padx=(0, theme.PAD))
        self.bar.set(0)
        self.label = ctk.CTkLabel(self, text="", anchor="w", font=theme.font(12),
                                  text_color=theme.TEXT_MUTED)
        self.label.grid(row=1, column=0, sticky="ew")
        self.cancel_btn = theme.neutral_button(self, "Cancel", on_cancel, width=90, height=30)
        self.cancel_btn.grid(row=0, column=1, rowspan=2)
        ToolTip(self.cancel_btn, "Stop after the current file (Esc)")
        self._indeterminate = False
        self.idle()

    def start(self, text: str = "", indeterminate: bool = False) -> None:
        self.bar.grid()
        self.cancel_btn.grid()
        self.cancel_btn.configure(state="normal", text="Cancel")
        self.set_indeterminate(indeterminate)
        self.label.configure(text=text)

    def set_indeterminate(self, value: bool) -> None:
        if value and not self._indeterminate:
            self.bar.configure(mode="indeterminate")
            self.bar.start()
        elif not value and self._indeterminate:
            self.bar.stop()
            self.bar.configure(mode="determinate")
        self._indeterminate = value

    def update_progress(self, fraction: Optional[float], text: str) -> None:
        if fraction is None:
            self.set_indeterminate(True)
        else:
            self.set_indeterminate(False)
            self.bar.set(max(0.0, min(1.0, fraction)))
        self.label.configure(text=text)

    def cancelling(self) -> None:
        self.cancel_btn.configure(state="disabled", text="Stopping…")

    def idle(self, text: str = "") -> None:
        self.set_indeterminate(False)
        self.bar.set(0)
        self.bar.grid_remove()
        self.cancel_btn.grid_remove()
        self.label.configure(text=text)
