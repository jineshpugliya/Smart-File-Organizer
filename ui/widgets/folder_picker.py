"""Labelled path field with a Browse button and optional Explorer drag-and-drop."""

from __future__ import annotations

import logging
import os
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from ui import theme
from ui.widgets.tooltip import ToolTip

log = logging.getLogger(__name__)

try:  # optional: pip install windnd
    import windnd  # type: ignore
except Exception:  # noqa: BLE001
    windnd = None


class FolderPicker(ctk.CTkFrame):
    def __init__(self, master, label: str, placeholder: str,
                 on_change: Optional[Callable[[str], None]] = None, **kw) -> None:
        super().__init__(master, fg_color="transparent", **kw)
        self.on_change = on_change
        self.columnconfigure(1, weight=1)
        ctk.CTkLabel(self, text=label, width=96, anchor="w",
                     font=theme.font(13, "bold")).grid(row=0, column=0, sticky="w")
        # No textvariable: CTkEntry hides its placeholder when one is attached.
        self.entry = ctk.CTkEntry(self, placeholder_text=placeholder,
                                  height=34, corner_radius=theme.RADIUS, font=theme.font(13))
        self.entry.grid(row=0, column=1, sticky="ew", padx=(0, theme.PAD))
        self.button = theme.neutral_button(self, "Browse…", self.browse, width=96, height=34)
        self.button.grid(row=0, column=2)
        ToolTip(self.button, f"Choose the {label.lower()} folder")
        self.entry.bind("<KeyRelease>", lambda _e: self._changed())
        self.entry.bind("<<Paste>>", lambda _e: self.after(10, self._changed))
        if windnd is not None:
            try:
                windnd.hook_dropfiles(self.entry, func=self._dropped, force_unicode=True)
            except Exception as exc:  # noqa: BLE001
                log.debug("drag and drop unavailable: %s", exc)

    def _dropped(self, files) -> None:
        if not files:
            return
        path = files[0]
        if isinstance(path, bytes):
            path = path.decode("mbcs", "replace")
        if os.path.isfile(path):
            path = os.path.dirname(path)
        self.after(0, lambda: self.set(path))

    def _changed(self) -> None:
        if self.on_change:
            self.on_change(self.get())

    def browse(self) -> None:
        initial = self.get() if os.path.isdir(self.get()) else os.path.expanduser("~")
        path = filedialog.askdirectory(parent=self, initialdir=initial, mustexist=False,
                                       title="Choose a folder")
        if path:
            self.set(os.path.normpath(path))

    def get(self) -> str:
        if self._placeholder_shown():
            return ""
        return self.entry.get().strip().strip('"')

    def _placeholder_shown(self) -> bool:
        return bool(getattr(self.entry, "_placeholder_text_active", False))

    def set(self, value: str) -> None:
        state = self.entry.cget("state")
        self.entry.configure(state="normal")
        self.entry.delete(0, "end")
        if value:
            self.entry.insert(0, value)
        else:
            # Restore the placeholder after clearing.
            self.entry._activate_placeholder()  # noqa: SLF001
        self.entry.configure(state=state)
        self._changed()

    def set_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.entry.configure(state=state)
        self.button.configure(state=state)
