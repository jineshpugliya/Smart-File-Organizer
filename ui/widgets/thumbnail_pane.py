"""Right-hand details pane: thumbnail, metadata, category, score bar and actions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import customtkinter as ctk
from PIL import Image

from core import config
from core.models import PlanEntry
from core.utils import format_mtime, format_size
from ui import theme
from ui.widgets.tooltip import ToolTip

if TYPE_CHECKING:  # pragma: no cover
    from ui.app_window import App

THUMB_SIZE = 276


class ThumbnailPane(ctk.CTkScrollableFrame):
    def __init__(self, master, app: "App", **kw) -> None:
        super().__init__(master, fg_color=theme.SURFACE, corner_radius=theme.RADIUS, **kw)
        self.app = app
        self.entry: Optional[PlanEntry] = None
        self._ctk_image: Optional[ctk.CTkImage] = None
        # CTkLabel.configure(image=None) does not clear the inner label, so a freed
        # image would leave it pointing at a deleted PhotoImage. Use a kept-alive blank.
        self._blank = ctk.CTkImage(Image.new("RGBA", (1, 1), (0, 0, 0, 0)), size=(1, 1))
        self.columnconfigure(0, weight=1)

        ctk.CTkLabel(self, text="PREVIEW", font=theme.font(11, "bold"),
                     text_color=theme.TEXT_MUTED, anchor="w").grid(
            row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        self.image_label = ctk.CTkLabel(self, text="", width=THUMB_SIZE, height=220,
                                        fg_color=theme.SURFACE_ALT, corner_radius=theme.RADIUS)
        self.image_label.grid(row=1, column=0, sticky="ew", padx=12)

        self.name = ctk.CTkLabel(self, text="", font=theme.font(14, "bold"), anchor="w",
                                 justify="left", wraplength=THUMB_SIZE)
        self.name.grid(row=2, column=0, sticky="ew", padx=12, pady=(10, 0))
        self.meta = ctk.CTkLabel(self, text="", font=theme.font(12), anchor="w", justify="left",
                                 text_color=theme.TEXT_MUTED, wraplength=THUMB_SIZE)
        self.meta.grid(row=3, column=0, sticky="ew", padx=12)

        badges = ctk.CTkFrame(self, fg_color="transparent")
        badges.grid(row=4, column=0, sticky="ew", padx=12, pady=(10, 0))
        self.cat_badge = ctk.CTkLabel(badges, text="", corner_radius=10, height=24,
                                      font=theme.font(12, "bold"), text_color="white")
        self.cat_badge.pack(side="left")
        self.low_badge = ctk.CTkLabel(badges, text="⚠ Low confidence", corner_radius=10,
                                      height=24, fg_color=theme.AMBER, text_color="#111827",
                                      font=theme.font(12, "bold"))
        self.dest = ctk.CTkLabel(self, text="", font=theme.font(12), anchor="w", justify="left",
                                 wraplength=THUMB_SIZE)
        self.dest.grid(row=5, column=0, sticky="ew", padx=12, pady=(8, 0))

        self.score_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.score_frame.grid(row=6, column=0, sticky="ew", padx=12, pady=(10, 0))
        self.score_frame.columnconfigure(0, weight=1)
        self.score_title = ctk.CTkLabel(self.score_frame, text="Notes score", anchor="w",
                                        font=theme.font(12, "bold"))
        self.score_title.grid(row=0, column=0, sticky="w")
        self.score_value = ctk.CTkLabel(self.score_frame, text="", font=theme.font(12, "bold"))
        self.score_value.grid(row=0, column=1, sticky="e")
        self.score_bar = ctk.CTkProgressBar(self.score_frame, height=10, corner_radius=5)
        self.score_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        self.score_hint = ctk.CTkLabel(self.score_frame, text="General  ←      →  Notes",
                                       font=theme.font(11), text_color=theme.TEXT_MUTED)
        self.score_hint.grid(row=2, column=0, columnspan=2)
        self.reason = ctk.CTkLabel(self, text="", font=theme.font(12), anchor="w",
                                   justify="left", wraplength=THUMB_SIZE)
        self.reason.grid(row=7, column=0, sticky="ew", padx=12, pady=(6, 0))

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=8, column=0, sticky="ew", padx=12, pady=(12, 12))
        actions.columnconfigure((0, 1), weight=1)
        self.notes_btn = ctk.CTkButton(
            actions, text="Move to Notes", height=32, corner_radius=theme.RADIUS,
            fg_color=config.CATEGORY_BY_KEY[config.CAT_NOTES].color, hover_color="#0D9488",
            command=lambda: self._override(config.CAT_NOTES))
        self.notes_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.general_btn = ctk.CTkButton(
            actions, text="Move to General", height=32, corner_radius=theme.RADIUS,
            fg_color=config.CATEGORY_BY_KEY[config.CAT_GENERAL].color, hover_color="#EA580C",
            command=lambda: self._override(config.CAT_GENERAL))
        self.general_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.toggle_btn = theme.neutral_button(actions, "Exclude", self._toggle, height=32)
        self.toggle_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(8, 0))
        self.reveal_btn = theme.neutral_button(actions, "Open file location", self._reveal,
                                               height=32)
        self.reveal_btn.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(8, 0))
        self.auto_btn = theme.neutral_button(actions, "↺  Reset to automatic category",
                                             self._reset_override, height=32)
        ToolTip(self.auto_btn, "Undo your manual choice; the classifier decides again")
        ToolTip(self.notes_btn, "Override: put this photo in Photos/Notes_and_Documents")
        ToolTip(self.general_btn, "Override: put this photo in Photos/General")
        self.show_nothing()

    # ------------------------------------------------------------------ #
    def _set_detail_visible(self, visible: bool) -> None:
        for w in (self.score_frame, self.reason, self.notes_btn.master):
            if visible:
                w.grid()
            else:
                w.grid_remove()

    def show_nothing(self, text: str = "Select a file to see its preview,\n"
                                       "category and classification reason.") -> None:
        self.entry = None
        self._group: Optional[tuple[list[PlanEntry], str]] = None
        self.image_label.configure(image=self._blank, text=text, text_color=theme.TEXT_MUTED,
                                   font=theme.font(12))
        self._ctk_image = None
        self.name.configure(text="")
        self.meta.configure(text="")
        self.cat_badge.configure(text="", fg_color="transparent")
        self.low_badge.pack_forget()
        self.dest.configure(text="")
        self._set_detail_visible(False)

    def show_group(self, entries: list[PlanEntry], title: str) -> None:
        self.show_nothing(text="")
        self._group = (entries, title)          # so refresh() can recount it
        self.image_label.configure(text="🗂", font=theme.font(48))
        selected = sum(1 for e in entries if e.will_run)
        size = sum(e.item.size for e in entries)
        self.name.configure(text=title)
        self.meta.configure(text=f"{len(entries):,} files · {format_size(size)}\n"
                                 f"{selected:,} selected to organise\n\n"
                                 "Space toggles · Del excludes · right-click for more")

    def show_entry(self, e: PlanEntry) -> None:
        self.entry = e
        self._group = None
        s = self.app.session
        self._set_detail_visible(True)
        self.image_label.configure(image=self._blank, text="Loading preview…",
                                   text_color=theme.TEXT_MUTED, font=theme.font(12))
        self.name.configure(text=e.item.name)
        dt = format_mtime(e.item.mtime_ns, "%d %b %Y, %H:%M")
        self.meta.configure(text=f"{format_size(e.item.size)} · {dt}\n{e.item.folder}")
        cat = config.CATEGORY_BY_KEY[e.category]
        self.cat_badge.configure(text=f"  {cat.label}  ", fg_color=cat.color)
        low = s is not None and s.is_low_confidence(e)
        if low:
            self.low_badge.pack(side="left", padx=(6, 0))
        else:
            self.low_badge.pack_forget()
        if e.duplicate_of:
            dest = f"Skipped — identical to existing file:\n{e.duplicate_of}"
        elif not e.checked:
            dest = "Excluded — this file stays where it is."
        elif s is not None:
            dest = "→ " + s.relative_dest(e) + ("   (renamed to avoid a clash)" if e.renamed else "")
        else:
            dest = ""
        self.dest.configure(text=dest)

        is_photo = e.item.ext in (config.IMAGE_EXT | config.RAW_EXT)
        a = e.analysis
        if a is not None and a.score is not None:
            self.score_frame.grid()
            self.score_bar.set(a.score)
            color = theme.AMBER if low else config.CATEGORY_BY_KEY[
                config.CAT_NOTES if a.score >= (s.settings.threshold if s else 0.55)
                else config.CAT_GENERAL].color
            self.score_bar.configure(progress_color=color)
            thr = s.settings.threshold if s else config.DEFAULT_THRESHOLD
            self.score_value.configure(text=f"{a.score:.2f}  (threshold {thr:.2f})")
        else:
            self.score_frame.grid_remove()
        reason = ""
        if a is not None:
            reason = ("Why: " if a.score is not None else "") + a.reason
            if a.ocr_used:
                reason += "\n(text checked with OCR)"
            if e.overridden:
                reason = "Category set manually.\n" + reason
        self.reason.configure(text=reason)
        state = "normal" if is_photo else "disabled"
        self.notes_btn.configure(state=state)
        self.general_btn.configure(state=state)
        if is_photo:
            self.notes_btn.master.grid()
        self.toggle_btn.configure(text="Exclude" if e.checked else "Include")
        if e.overridden:
            self.auto_btn.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        else:
            self.auto_btn.grid_remove()
        self.app.request_thumbnail(e)

    def set_thumbnail(self, entry_id: int, image: Optional[Image.Image],
                      key: Optional[tuple] = None) -> None:
        # Entry ids restart at 0 on every scan, so also match the file itself: a
        # late preview from the previous scan must not land on a different file.
        e = self.entry
        if e is None or e.id != entry_id or (
                key is not None and tuple(key[:2]) != (e.item.path, e.item.mtime_ns)):
            return
        if image is None:
            self.image_label.configure(image=self._blank, text="No preview available")
            return
        w, h = image.size
        scale = min(THUMB_SIZE / w, 260 / h, 1.0)
        size = (max(1, int(w * scale)), max(1, int(h * scale)))
        new = ctk.CTkImage(light_image=image, dark_image=image, size=size)
        # Switch the label first, then drop the old image (deleting a PhotoImage that a
        # label still shows raises "image doesn't exist").
        self.image_label.configure(image=new, text="")
        self._ctk_image = new

    # ------------------------------------------------------------------ #
    def _override(self, category: str) -> None:
        if self.entry is not None:
            self.app.override([self.entry.id], category)

    def _reset_override(self) -> None:
        if self.entry is not None:
            self.app.reset_override([self.entry.id])

    def _toggle(self) -> None:
        if self.entry is not None:
            self.app.set_checked([self.entry.id], not self.entry.checked)

    def _reveal(self) -> None:
        if self.entry is not None:
            self.app.reveal(self.entry.item.path)

    def refresh(self) -> None:
        if self._group is not None:
            entries, title = self._group
            self.show_group(entries, title)
        elif self.entry is not None:
            s = self.app.session
            if s is not None and self.entry.id in s.by_id:
                self.show_entry(s.by_id[self.entry.id])
            else:
                self.show_nothing()
