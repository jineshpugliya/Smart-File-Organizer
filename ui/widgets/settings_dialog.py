"""Settings dialog: categories, photo classification / OCR, ignore list."""

from __future__ import annotations

import copy
import os
import tkinter as tk
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from core import config
from core.image_analyzer import EasyOcrEngine, TesseractOcr, find_tesseract
from core.settings import IgnoreList, Settings
from ui import theme
from ui.widgets.dialogs import Dialog
from ui.widgets.tooltip import ToolTip

HISTORY_CHOICES = ("5", "10", "20", "50", "100")
OCR_LABELS = {"tesseract": "Tesseract", "easyocr": "EasyOCR (handwriting)", "none": "Off"}


class SettingsDialog(Dialog):
    def __init__(self, master, settings: Settings, on_clear_cache: Callable[[], None],
                 on_open_logs: Callable[[], None]) -> None:
        super().__init__(master, "Settings", width=640, height=640, resizable=True)
        self.original = settings
        self.s = copy.deepcopy(settings)
        self.on_clear_cache = on_clear_cache
        self.minsize(560, 560)

        tabs = ctk.CTkTabview(self, fg_color=theme.SURFACE, corner_radius=theme.RADIUS,
                              segmented_button_selected_color=theme.ACCENT)
        tabs.pack(fill="both", expand=True, padx=16, pady=(10, 0))
        self._build_general(tabs.add("General"))
        self._build_photos(tabs.add("Photos & OCR"))
        self._build_ignore(tabs.add("Ignore list"))

        foot = ctk.CTkFrame(self, fg_color="transparent")
        # packed ahead of the tabs so a short screen shrinks the tabs, not the buttons
        foot.pack(fill="x", padx=16, pady=14, side="bottom", before=tabs)
        theme.neutral_button(foot, "Reset to defaults", self._reset, width=140,
                             height=34).pack(side="left")
        link = ctk.CTkButton(foot, text="Open log folder", fg_color="transparent",
                             hover_color=theme.NEUTRAL_BTN, text_color=theme.ACCENT,
                             width=110, height=34, command=on_open_logs)
        link.pack(side="left", padx=8)
        theme.primary_button(foot, "Save", self._save, width=110, height=34).pack(side="right")
        theme.neutral_button(foot, "Cancel", self.cancel, width=100, height=34).pack(
            side="right", padx=8)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _section(parent, title: str, subtitle: str = "") -> None:
        ctk.CTkLabel(parent, text=title, font=theme.font(14, "bold"), anchor="w").pack(
            fill="x", padx=8, pady=(12, 0))
        if subtitle:
            ctk.CTkLabel(parent, text=subtitle, font=theme.font(12), anchor="w", justify="left",
                         text_color=theme.TEXT_MUTED, wraplength=540).pack(fill="x", padx=8)

    def _switch(self, parent, text: str, value: bool, tip: str = "") -> tk.BooleanVar:
        var = tk.BooleanVar(value=value)
        sw = ctk.CTkSwitch(parent, text=text, variable=var, font=theme.font(13),
                           progress_color=theme.ACCENT)
        sw.pack(fill="x", padx=12, pady=4)
        if tip:
            ToolTip(sw, tip)
        return var

    def _build_general(self, tab) -> None:
        frame = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        frame.pack(fill="both", expand=True)
        self._section(frame, "What to organise")
        self.v_others = self._switch(frame, "Organise other files (into Others/)",
                                     self.s.organize_others,
                                     "Off: unknown file types are listed but left in place")
        self.v_optional: dict[str, tk.BooleanVar] = {}
        for cat in config.OPTIONAL_CATEGORIES:
            exts = ", ".join(sorted(cat.extensions)[:6]) + ", …"
            self.v_optional[cat.key] = self._switch(
                frame, f"{cat.label} folder  ({exts})",
                bool(self.s.optional_categories.get(cat.key)))
        self._section(frame, "How to organise")
        self.v_preserve = self._switch(frame, "Preserve source subfolder structure",
                                       self.s.preserve_structure,
                                       "e.g. Documents/2024/Taxes/file.pdf instead of "
                                       "Documents/file.pdf")
        self.v_dups = self._switch(frame, "Skip duplicates (identical content already present)",
                                   self.s.skip_duplicates,
                                   "Compares size, then a quick hash, then a full hash")
        self.v_hidden = self._switch(frame, "Skip hidden and system files", self.s.skip_hidden)
        self._section(frame, "History")
        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=4)
        ctk.CTkLabel(row, text="Keep the last", font=theme.font(13)).pack(side="left")
        self.v_history = tk.StringVar(value=str(self.s.history_limit))
        values = list(HISTORY_CHOICES)
        if self.v_history.get() not in values:
            values.append(self.v_history.get())
        ctk.CTkOptionMenu(row, values=values, variable=self.v_history, width=80).pack(
            side="left", padx=8)
        ctk.CTkLabel(row, text="runs (only the latest run can be undone)",
                     font=theme.font(13)).pack(side="left")

    def _build_photos(self, tab) -> None:
        frame = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        frame.pack(fill="both", expand=True)
        self._section(frame, "Notes & Documents threshold",
                      "Photos scoring at or above the threshold go to Notes_and_Documents. "
                      "Lower it to catch more notes; raise it to be stricter. Changes apply "
                      "instantly to the current preview.")
        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=6)
        ctk.CTkLabel(row, text="More General", font=theme.font(11),
                     text_color=theme.TEXT_MUTED).pack(side="left")
        self.v_threshold = tk.DoubleVar(value=self.s.threshold)
        self.thr_label = ctk.CTkLabel(row, text="", width=48, font=theme.font(13, "bold"))
        ctk.CTkLabel(row, text="More Notes", font=theme.font(11),
                     text_color=theme.TEXT_MUTED).pack(side="right")
        self.thr_label.pack(side="right", padx=6)
        slider = ctk.CTkSlider(row, from_=0.80, to=0.30, number_of_steps=50,
                               variable=self.v_threshold, button_color=theme.ACCENT,
                               command=lambda _v: self._thr_text())
        slider.pack(side="left", fill="x", expand=True, padx=8)
        self._thr_text()

        self._section(frame, "OCR engine",
                      "OCR double-checks photos the image heuristics are unsure about. "
                      "Tesseract is fast for printed text. EasyOCR is better for handwriting but "
                      "needs a separate install (pip install easyocr) and a one-time model "
                      "download (~100 MB).")
        self.v_ocr = tk.StringVar(value=OCR_LABELS[self.s.ocr_engine])
        ctk.CTkSegmentedButton(frame, values=list(OCR_LABELS.values()), variable=self.v_ocr,
                               selected_color=theme.ACCENT).pack(fill="x", padx=12, pady=6)

        self._section(frame, "Tesseract location",
                      "Leave empty to auto-detect (PATH, C:\\Program Files\\Tesseract-OCR, or a "
                      "copy bundled next to the app).")
        prow = ctk.CTkFrame(frame, fg_color="transparent")
        prow.pack(fill="x", padx=12, pady=4)
        self.v_tess = tk.StringVar(value=self.s.tesseract_path)
        ctk.CTkEntry(prow, textvariable=self.v_tess, height=32,
                     placeholder_text="C:\\Program Files\\Tesseract-OCR\\tesseract.exe").pack(
            side="left", fill="x", expand=True)
        theme.neutral_button(prow, "Browse…", self._browse_tess, width=80, height=32).pack(
            side="left", padx=6)
        theme.neutral_button(prow, "Test", self._test_ocr, width=60, height=32).pack(side="left")
        self.ocr_status = ctk.CTkLabel(frame, text="", font=theme.font(12), anchor="w",
                                       justify="left", wraplength=540)
        self.ocr_status.pack(fill="x", padx=12, pady=(4, 0))
        self._test_ocr(quiet=True)

        self._section(frame, "Cache", "Analysis results are cached so re-scans are instant.")
        theme.neutral_button(frame, "Clear analysis cache", self._clear_cache, width=170,
                             height=32).pack(anchor="w", padx=12, pady=6)

    def _build_ignore(self, tab) -> None:
        frame = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        frame.pack(fill="both", expand=True)
        self._section(frame, "Ignored extensions", "Comma separated, e.g.  log, bak, ini")
        self.t_ext = ctk.CTkTextbox(frame, height=60, font=theme.font(12))
        self.t_ext.pack(fill="x", padx=12, pady=4)
        self.t_ext.insert("end", ", ".join(self.s.ignore.extensions))
        self._section(frame, "Ignored folders",
                      "One per line. A plain name (node_modules) matches anywhere; a full path "
                      "matches only that folder.")
        self.t_dirs = ctk.CTkTextbox(frame, height=110, font=theme.font(12))
        self.t_dirs.pack(fill="x", padx=12, pady=4)
        self.t_dirs.insert("end", "\n".join(self.s.ignore.folders))
        self._section(frame, "Ignored file name patterns", "One per line, e.g.  *.bak  or  "
                                                           "backup_*")
        self.t_pat = ctk.CTkTextbox(frame, height=90, font=theme.font(12))
        self.t_pat.pack(fill="x", padx=12, pady=4)
        self.t_pat.insert("end", "\n".join(self.s.ignore.patterns))

    # ------------------------------------------------------------------ #
    def _thr_text(self) -> None:
        self.thr_label.configure(text=f"{self.v_threshold.get():.2f}")

    def _browse_tess(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="Locate tesseract.exe",
                                          filetypes=[("tesseract.exe", "tesseract.exe"),
                                                     ("Programs", "*.exe")])
        if path:
            self.v_tess.set(os.path.normpath(path))
            self._test_ocr()

    def _test_ocr(self, quiet: bool = False) -> None:
        engine = self._ocr_key()
        if engine == "none":
            self.ocr_status.configure(text="OCR is off: heuristics only.",
                                      text_color=theme.TEXT_MUTED)
            return
        if engine == "easyocr":
            if EasyOcrEngine.available():
                self.ocr_status.configure(text="✓ EasyOCR is installed.", text_color=theme.SUCCESS)
            else:
                self.ocr_status.configure(text="EasyOCR is not installed (pip install easyocr). "
                                               "Tesseract will be used instead.",
                                          text_color=theme.AMBER)
            return
        exe = find_tesseract(self.v_tess.get().strip())
        if not exe:
            self.ocr_status.configure(
                text="✕ Tesseract not found. Install it from the UB-Mannheim build (see README) "
                     "or browse to tesseract.exe. Photos will use heuristics only.",
                text_color=theme.DANGER)
            return
        if quiet:
            self.ocr_status.configure(text=f"✓ Found: {exe}", text_color=theme.SUCCESS)
            return
        try:
            version = TesseractOcr(exe).version()
            self.ocr_status.configure(text=f"✓ {version}\n{exe}", text_color=theme.SUCCESS)
        except Exception as exc:  # noqa: BLE001
            self.ocr_status.configure(text=f"✕ Could not run Tesseract: {exc}",
                                      text_color=theme.DANGER)

    def _clear_cache(self) -> None:
        self.on_clear_cache()
        self.ocr_status.configure(text="Analysis cache cleared.", text_color=theme.SUCCESS)

    def _ocr_key(self) -> str:
        label = self.v_ocr.get()
        return next((k for k, v in OCR_LABELS.items() if v == label), "tesseract")

    def _reset(self) -> None:
        from ui.widgets.dialogs import ask
        if not ask(self, "Reset settings",
                   "Reset every setting to its default?",
                   [("Cancel", False, "neutral"), ("Reset", True, "danger")],
                   kind="warning",
                   detail="This includes the ignore list, threshold and OCR settings. "
                          "Your folders, mode and theme are kept."):
            return
        defaults = Settings()
        keep = {k: getattr(self.original, k) for k in ("source", "dest", "mode", "theme",
                                                       "include_subfolders", "window_geometry",
                                                       "tesseract_notice_shown")}
        for k, v in keep.items():
            setattr(defaults, k, v)
        self.close(("reset", defaults))

    def _save(self) -> None:
        s = self.s
        s.organize_others = self.v_others.get()
        s.optional_categories = {k: v.get() for k, v in self.v_optional.items()}
        s.preserve_structure = self.v_preserve.get()
        s.skip_duplicates = self.v_dups.get()
        s.skip_hidden = self.v_hidden.get()
        s.history_limit = int(self.v_history.get())
        s.threshold = round(float(self.v_threshold.get()), 2)
        s.ocr_engine = self._ocr_key()
        s.tesseract_path = self.v_tess.get().strip().strip('"').strip()  # "Copy as path"
        s.ignore = IgnoreList(
            extensions=[x.strip() for x in self.t_ext.get("1.0", "end").replace("\n", ",")
                        .split(",") if x.strip()],
            folders=[x.strip() for x in self.t_dirs.get("1.0", "end").splitlines() if x.strip()],
            patterns=[x.strip() for x in self.t_pat.get("1.0", "end").splitlines() if x.strip()],
        )
        s.validate()
        self.close(("save", s))


def open_settings(master, settings: Settings, on_clear_cache, on_open_logs) -> Optional[tuple]:
    return SettingsDialog(master, settings, on_clear_cache, on_open_logs).show()
