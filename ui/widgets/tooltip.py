"""Hover tooltips for any Tk / CustomTkinter widget."""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional, Union

from ui import theme

TextSource = Union[str, Callable[[], str]]


class ToolTip:
    DELAY_MS = 500

    def __init__(self, widget: tk.Misc, text: TextSource) -> None:
        self.widget = widget
        self.text = text
        self._after: Optional[str] = None
        self._tip: Optional[tk.Toplevel] = None
        for seq, fn in (("<Enter>", self._schedule), ("<Leave>", self._hide),
                        ("<ButtonPress>", self._hide)):
            try:
                widget.bind(seq, fn, add="+")
            except NotImplementedError:
                # Some CTk widgets (e.g. CTkSegmentedButton) refuse bind(); bind on the
                # underlying Tk frame instead.
                tk.Misc.bind(widget, seq, fn, "+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after = self.widget.after(self.DELAY_MS, self._show)

    def _cancel(self) -> None:
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _show(self) -> None:
        text = self.text() if callable(self.text) else self.text
        if not text or self._tip is not None:
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        except tk.TclError:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        bg = "#111827" if not theme.is_dark() else "#E5E7EB"
        fg = "#F9FAFB" if not theme.is_dark() else "#111827"
        tk.Label(tip, text=text, justify="left", background=bg, foreground=fg,
                 font=(theme.FONT, 9), padx=8, pady=5, wraplength=360).pack()
        tip.wm_geometry(f"+{x}+{y}")
        self._tip = tip

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None
