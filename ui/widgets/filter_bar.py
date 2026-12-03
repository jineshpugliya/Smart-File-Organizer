"""Search box, category chips, "low confidence only" switch and extension tools."""

from __future__ import annotations

import tkinter as tk
from collections import Counter
from typing import Callable, Optional

import customtkinter as ctk

from core import config
from ui import theme
from ui.widgets.keyboard import enable_keyboard
from ui.widgets.tooltip import ToolTip


class FilterBar(ctk.CTkFrame):
    def __init__(self, master, on_change: Callable[[], None],
                 on_extensions: Callable[[], None], **kw) -> None:
        super().__init__(master, fg_color="transparent", **kw)
        self.on_change = on_change
        self.hidden: set[str] = set()
        self._after: Optional[str] = None
        self._chips: dict[str, ctk.CTkButton] = {}
        self._counts: Counter = Counter()

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x")
        self.search = ctk.CTkEntry(top, height=32,
                                   placeholder_text="Search name or folder…  (.jpg = by type)",
                                   corner_radius=theme.RADIUS, font=theme.font(13))
        self.search.pack(side="left", fill="x", expand=True, padx=(0, theme.PAD))
        ToolTip(self.search, "Filter the list (Ctrl+F). Type .pdf to show one file type.")
        self.search.bind("<KeyRelease>", lambda _e: self._debounced())

        self.low_conf = ctk.CTkSwitch(top, text="Low confidence only", font=theme.font(12),
                                      command=self._changed, progress_color=theme.AMBER)
        self.low_conf.pack(side="left", padx=(0, theme.PAD))
        ToolTip(self.low_conf, "Show only photos the classifier is unsure about, "
                               "plus files that need review")
        self.ext_btn = theme.neutral_button(top, "Exclude types…", on_extensions,
                                            width=120, height=32)
        self.ext_btn.pack(side="left")
        ToolTip(self.ext_btn, "Include or exclude whole file extensions, e.g. every .txt")

        # Packed only while it holds chips: an empty CTkFrame requests its default
        # 200 px height, which would squeeze the preview tree before the first scan.
        self.chip_row = ctk.CTkFrame(self, fg_color="transparent", height=1)
        # Chips wrap onto as many lines as the width needs (flow layout). Each chip is
        # a child of chip_row packed *into* one of these line frames (pack -in); the
        # lines are created before any chip so they never stack above (hide) one.
        self._lines = [ctk.CTkFrame(self.chip_row, fg_color="transparent", height=1)
                       for _ in config.CATEGORIES]
        self._layout: tuple[int, ...] = ()
        tk.Misc.bind(self, "<Configure>", self._on_resize, "+")

    # ------------------------------------------------------------------ #
    def _debounced(self) -> None:
        if self._after:
            self.after_cancel(self._after)
        self._after = self.after(250, self._changed)

    def _changed(self) -> None:
        self._after = None
        self.on_change()

    @property
    def text(self) -> str:
        if getattr(self.search, "_placeholder_text_active", False):
            return ""
        return self.search.get().strip()

    @property
    def low_confidence_only(self) -> bool:
        return bool(self.low_conf.get())

    def focus_search(self) -> None:
        self.search.focus_set()
        self.search.select_range(0, "end")

    def set_counts(self, counts: Counter) -> None:
        self._counts = counts
        for chip in self._chips.values():
            chip.destroy()
        self._chips.clear()
        self.hidden &= set(counts)
        for cat in config.CATEGORIES:
            n = counts.get(cat.key, 0)
            if not n:
                continue
            chip = ctk.CTkButton(self.chip_row, text=f"●  {cat.label}  {n:,}", height=28,
                                 width=10, corner_radius=14, font=theme.font(12),
                                 command=lambda k=cat.key: self._toggle(k))
            ToolTip(chip, "Click to show or hide this category")
            self._chips[cat.key] = chip
            self._style_chip(cat.key)
        self._layout = ()
        if self._chips:
            self.chip_row.pack(fill="x", pady=(theme.PAD, 0))
            self.update_idletasks()                 # chips need their real widths
            self._flow()
            enable_keyboard(self.chip_row)
        else:
            for line in self._lines:
                line.pack_forget()
            self.chip_row.pack_forget()

    def _on_resize(self, event: tk.Event) -> None:
        if event.widget is self and self._chips:
            self._flow(event.width)

    def _flow(self, width: int = 0) -> None:
        """Lay the chips out left to right, starting a new line when one is full."""
        chips = list(self._chips.values())
        width = width or self.winfo_width()
        if not chips or width <= 1:
            return
        gap = round(6 * self._get_widget_scaling())
        counts: list[int] = [0]
        used = 0
        for chip in chips:
            w = chip.winfo_reqwidth() + gap
            if counts[-1] and used + w > width:
                counts.append(0)
                used = 0
            counts[-1] += 1
            used += w
        layout = tuple(counts)
        if layout == self._layout:
            return                                  # height-only change: nothing to do
        self._layout = layout
        for chip in chips:
            chip.pack_forget()
        for line in self._lines:
            line.pack_forget()
        it = iter(chips)
        for line, n in zip(self._lines, counts):
            line.pack(fill="x")
            for _ in range(n):
                next(it).pack(in_=line, side="left", padx=(0, 6), pady=2)

    def _style_chip(self, key: str) -> None:
        chip = self._chips[key]
        color = theme.category_color(key)
        if key in self.hidden:
            chip.configure(fg_color=theme.CHIP_OFF, hover_color=theme.NEUTRAL_BTN_HOVER,
                           text_color=theme.TEXT_MUTED, text_color_disabled=theme.TEXT_MUTED)
        else:
            chip.configure(fg_color=color, hover_color=color, text_color="white",
                           text_color_disabled="#F3F4F6")

    def _toggle(self, key: str) -> None:
        if key in self.hidden:
            self.hidden.discard(key)
        else:
            self.hidden.add(key)
        self._style_chip(key)
        self._changed()

    def reset(self) -> None:
        self.hidden.clear()
        if self.text:
            self.search.delete(0, "end")
            focused = self.focus_get()
            if focused is not None and str(focused).startswith(str(self.search)):
                # Showing the placeholder in a focused entry makes it real text that
                # the next keystroke appends to: leave the field empty and focused.
                pass
            else:
                self.search._activate_placeholder()  # noqa: SLF001
        self.low_conf.deselect()
        for k in self._chips:
            self._style_chip(k)

    def set_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for w in (self.search, self.low_conf, self.ext_btn, *self._chips.values()):
            w.configure(state=state)
