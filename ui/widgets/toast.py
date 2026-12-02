"""Non-blocking toast notifications placed in the bottom-right of the window."""

from __future__ import annotations

import tkinter as tk
from typing import Optional

import customtkinter as ctk

from ui import theme

_KIND_COLORS = {
    "info": (theme.ACCENT, "white"),
    "success": (theme.SUCCESS, "white"),
    "warning": (theme.AMBER, "#111827"),
    "error": (theme.DANGER, "white"),
}


class ToastManager:
    def __init__(self, root: ctk.CTk) -> None:
        self.root = root
        self._toast: Optional[ctk.CTkFrame] = None
        self._after: Optional[str] = None

    def show(self, message: str, kind: str = "info", duration_ms: int = 3500) -> None:
        self.hide()
        bg, fg = _KIND_COLORS.get(kind, _KIND_COLORS["info"])
        frame = ctk.CTkFrame(self.root, fg_color=bg, corner_radius=theme.RADIUS)
        label = ctk.CTkLabel(frame, text=message, text_color=fg, font=theme.font(13),
                             wraplength=420, justify="left")
        label.pack(side="left", padx=(14, 6), pady=10)
        close = ctk.CTkButton(frame, text="✕", width=24, height=24, fg_color="transparent",
                              hover_color=bg, text_color=fg, command=self.hide)
        close.pack(side="right", padx=(0, 8))
        frame.place(relx=1.0, rely=1.0, x=-20, y=-110, anchor="se")
        frame.lift()
        for w in (frame, label):
            w.bind("<Button-1>", lambda _e: self.hide())
        self._toast = frame
        self._after = self.root.after(duration_ms, self.hide)

    def hide(self) -> None:
        if self._after:
            try:
                self.root.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        if self._toast is not None:
            try:
                self._toast.destroy()
            except tk.TclError:
                pass
            self._toast = None
