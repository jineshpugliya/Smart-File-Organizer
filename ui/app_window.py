"""Main window. Heavy work runs in worker threads that talk to the UI through a
``queue.Queue`` polled with ``after()``; widgets are only touched on the main thread.
"""

from __future__ import annotations

import copy
import gc
import logging
import os
import queue
import re
import threading
import time
import tkinter as tk
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from tkinter import filedialog
from typing import Any, Optional

import customtkinter as ctk
from PIL import Image, ImageOps

from core import __version__, config
from core.cache import AnalysisCache
from core.classifier import Classifier
from core.executor import Executor, Progress, space_warnings
from core.history import HistoryStore
from core.image_analyzer import ImageAnalyzer
from core.models import ExecutionResult, PlanEntry, RunRecord
from core.planner import Planner
from core.scanner import Scanner, validate_folders
from core.session import Filters, ReviewSession
from core.settings import Settings, SettingsStore
from core.utils import (clean_folder_input, format_duration, format_size, long_path,
                        norm_key, open_folder, plain_path, resource_path, reveal_file)
from ui import theme
from ui.widgets import dialogs
from ui.widgets.filter_bar import FilterBar
from ui.widgets.folder_picker import FolderPicker
from ui.widgets.history_dialog import open_history
from ui.widgets.keyboard import enable_keyboard
from ui.widgets.preview_tree import PreviewTree
from ui.widgets.progress_panel import ProgressPanel
from ui.widgets.settings_dialog import open_settings
from ui.widgets.stepper import Stepper
from ui.widgets.thumbnail_pane import ThumbnailPane
from ui.widgets.toast import ToastManager
from ui.widgets.tooltip import ToolTip

log = logging.getLogger(__name__)

POLL_MS = 40
THUMB_CACHE_SIZE = 96

TESSERACT_HELP = (
    "Photos were classified with image heuristics only, because Tesseract OCR is not "
    "installed. That works well for most photos; OCR improves accuracy on borderline "
    "cases.\n\nTo enable it:\n"
    "1. Download the Windows installer from github.com/UB-Mannheim/tesseract/wiki\n"
    "2. Install it (default: C:\\Program Files\\Tesseract-OCR)\n"
    "3. Scan again. If it is installed elsewhere, set the path in Settings → Photos & OCR.")


class App(ctk.CTk):
    def __init__(self) -> None:
        self.settings_store = SettingsStore()
        self.settings: Settings = self.settings_store.load()
        ctk.set_appearance_mode(self.settings.theme)
        ctk.set_default_color_theme("blue")
        super().__init__(fg_color=theme.BG)

        self.history = HistoryStore()
        self._interrupted = self.history.recover_interrupted()
        self.cache = AnalysisCache()
        self.session: Optional[ReviewSession] = None
        self.queue: "queue.Queue[tuple]" = queue.Queue()
        self.cancel_event: Optional[threading.Event] = None
        self.busy: Optional[str] = None
        self._closing = False
        self._modal_open = 0        # maintained by dialogs.Dialog.show()
        self._validate_after: Optional[str] = None
        self._folders_ok = False
        self._task_started = 0.0
        self._last_result: Optional[ExecutionResult] = None
        # Tk objects must only be finalised on the main thread. Destroyed CTk widgets
        # form reference cycles; if the cyclic GC ran inside a worker thread their
        # finalisers would call into Tcl from the wrong thread and crash the process.
        # So automatic GC is disabled and collection is driven from the UI poll loop.
        gc.disable()
        self._poll_count = 0
        self.thumb_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="thumb")
        self.thumb_cache: "OrderedDict[tuple, Optional[Image.Image]]" = OrderedDict()

        self.title(config.APP_NAME)
        self._apply_initial_geometry()
        icon = resource_path("assets/icon.ico")
        if icon.exists():
            try:
                self.iconbitmap(str(icon))
            except tk.TclError:
                pass

        self.scaling = ctk.ScalingTracker.get_window_scaling(self)
        theme.style_treeview(self, self.scaling)
        self.icons = theme.IconFactory(self, self.scaling)
        self.toast = ToastManager(self)
        self._build()
        self._bind_keys()

        self.source_picker.set(self.settings.source)
        self.dest_picker.set(self.settings.dest)
        self.subfolders_var.set(self.settings.include_subfolders)
        self.mode_var.set("Move" if self.settings.mode == "move" else "Copy")
        self._validate_now()
        self._update_footer()
        self._refresh_undo_button()
        enable_keyboard(self)            # Tab / Space / Enter for every CTk control

        ctk.AppearanceModeTracker.add(self._on_appearance_mode, self)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(POLL_MS, self._poll)
        if self._interrupted:
            self.after(600, lambda: self.toast.show(
                "A previous run was interrupted. Use “Undo last run” to roll it back.",
                "warning", 7000))

    # ================================================================== #
    # layout
    # ================================================================== #
    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        P = theme.PAD

        # --- header --------------------------------------------------------
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=2 * P, pady=(2 * P, P))
        header.columnconfigure(1, weight=1)
        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(brand, text="🗂", font=theme.font(24)).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(brand, text=config.APP_NAME, font=theme.font(20, "bold")).pack(side="left")
        ctk.CTkLabel(brand, text=f"v{__version__} · offline", font=theme.font(11),
                     text_color=theme.TEXT_MUTED).pack(side="left", padx=(8, 0), pady=(6, 0))
        self.stepper = Stepper(header)
        self.stepper.grid(row=0, column=1)
        right = ctk.CTkFrame(header, fg_color="transparent")
        right.grid(row=0, column=2, sticky="e")
        self.theme_var = tk.StringVar(value=self.settings.theme)
        theme_menu = ctk.CTkOptionMenu(right, values=list(config.THEMES), width=100, height=32,
                                       variable=self.theme_var, command=self._set_theme,
                                       fg_color=theme.NEUTRAL_BTN, button_color=theme.NEUTRAL_BTN,
                                       button_hover_color=theme.NEUTRAL_BTN_HOVER,
                                       text_color=theme.TEXT, font=theme.font(12))
        theme_menu.pack(side="left")
        ToolTip(theme_menu, "Theme: follow Windows, or force light / dark")
        self.undo_btn = theme.neutral_button(right, "↶  Undo", lambda: self.undo_run(),
                                             width=84, height=32)
        self.undo_btn.pack(side="left", padx=(P, 0))
        ToolTip(self.undo_btn, "Undo last run: moved files go back, copies are removed "
                               "(Ctrl+Z)")
        self.history_btn = theme.neutral_button(right, "History", self.show_history, width=90,
                                                height=32)
        self.history_btn.pack(side="left", padx=(P, 0))
        ToolTip(self.history_btn, "Past runs and their results (Ctrl+H)")
        self.settings_btn = theme.neutral_button(right, "Settings", self.show_settings,
                                                 width=90, height=32)
        self.settings_btn.pack(side="left", padx=(P, 0))
        ToolTip(self.settings_btn, "Threshold, OCR, categories, ignore list (Ctrl+,)")

        # --- folders + options ---------------------------------------------
        card = ctk.CTkFrame(self, fg_color=theme.SURFACE, corner_radius=theme.RADIUS)
        card.grid(row=1, column=0, sticky="ew", padx=2 * P, pady=P)
        card.columnconfigure(0, weight=1)
        self.source_picker = FolderPicker(card, "Source", "Messy folder to organise, "
                                          "e.g. C:\\Users\\me\\Downloads",
                                          on_change=lambda _v: self._schedule_validate())
        self.source_picker.grid(row=0, column=0, sticky="ew", padx=2 * P, pady=(2 * P, P))
        self.dest_picker = FolderPicker(card, "Destination", "Clean folder that receives the "
                                        "organised files", on_change=lambda _v: self._schedule_validate())
        self.dest_picker.grid(row=1, column=0, sticky="ew", padx=2 * P, pady=(0, P))
        opts = ctk.CTkFrame(card, fg_color="transparent")
        opts.grid(row=2, column=0, sticky="ew", padx=2 * P, pady=(0, 2 * P))
        opts.columnconfigure(3, weight=1)
        self.subfolders_var = tk.BooleanVar(value=True)
        self.subfolders_cb = ctk.CTkCheckBox(opts, text="Include subfolders",
                                             variable=self.subfolders_var, font=theme.font(13),
                                             command=self._subfolders_changed)
        self.subfolders_cb.grid(row=0, column=0, padx=(96, 2 * P))
        ctk.CTkLabel(opts, text="Mode", font=theme.font(13, "bold")).grid(row=0, column=1,
                                                                         padx=(0, P))
        self.mode_var = tk.StringVar(value="Copy")
        self.mode_btn = ctk.CTkSegmentedButton(opts, values=["Copy", "Move"],
                                               variable=self.mode_var, command=self._mode_changed,
                                               selected_color=theme.ACCENT, font=theme.font(13))
        self.mode_btn.grid(row=0, column=2)
        ToolTip(self.mode_btn, "Copy (safest) keeps the originals. Move removes them from the "
                               "source. Both can be undone.")
        self.validation = ctk.CTkLabel(opts, text="", font=theme.font(12), anchor="w",
                                       justify="left", wraplength=460)
        self.validation.grid(row=0, column=3, sticky="ew", padx=2 * P)
        self.scan_btn = theme.primary_button(opts, "Scan", self.start_scan, width=130, height=36)
        self.scan_btn.grid(row=0, column=4)
        ToolTip(self.scan_btn, "Scan and build a preview. Nothing is changed on disk. (F5)")

        # --- main: tree + preview -----------------------------------------
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=2, column=0, sticky="nsew", padx=2 * P, pady=P)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(0, weight=1)
        left = ctk.CTkFrame(main, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, P))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self.filter_bar = FilterBar(left, on_change=self._filters_changed,
                                    on_extensions=self.show_extensions)
        self.filter_bar.grid(row=0, column=0, sticky="ew", pady=(0, P))
        self.tree = PreviewTree(left, self)
        self.tree.icons = self.icons
        self.tree.grid(row=1, column=0, sticky="nsew")
        self.pane = ThumbnailPane(main, self, width=310)
        self.pane.grid(row=0, column=1, sticky="nsew")

        # --- footer ---------------------------------------------------------
        foot = ctk.CTkFrame(self, fg_color=theme.SURFACE, corner_radius=theme.RADIUS)
        foot.grid(row=3, column=0, sticky="ew", padx=2 * P, pady=(P, 2 * P))
        foot.columnconfigure(0, weight=1)
        self.summary = ctk.CTkLabel(foot, text="", font=theme.font(13, "bold"), anchor="w")
        self.summary.grid(row=0, column=0, sticky="ew", padx=2 * P, pady=(P + 2, 0))
        self.progress = ProgressPanel(foot, on_cancel=self.cancel_task)
        self.progress.grid(row=1, column=0, sticky="ew", padx=2 * P, pady=(2, P + 2))
        btns = ctk.CTkFrame(foot, fg_color="transparent")
        btns.grid(row=0, column=1, rowspan=2, padx=2 * P, pady=P)
        self.export_btn = theme.neutral_button(btns, "Export plan…", self.export_plan,
                                               width=120, height=40)
        self.export_btn.pack(side="left", padx=(0, P))
        ToolTip(self.export_btn, "Save the full plan as a CSV file before applying (Ctrl+E)")
        self.apply_btn = theme.primary_button(btns, "Apply  ▶", self.apply, width=170, height=40)
        self.apply_btn.configure(font=theme.font(15, "bold"))
        self.apply_btn.pack(side="left")
        ToolTip(self.apply_btn, "Copy or move the selected files (Ctrl+Enter)")

    def _apply_initial_geometry(self) -> None:
        """Fit the window to the screen (CTk geometry is in unscaled units)."""
        scale = ctk.ScalingTracker.get_window_scaling(self) or 1.0
        sw = int(self.winfo_screenwidth() / scale)
        sh = int(self.winfo_screenheight() / scale)
        self.minsize(min(1000, sw - 40), min(620, sh - 80))
        saved = self.settings.window_geometry
        m = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", saved or "")
        if m:
            w, h, x, y = (int(v) for v in m.groups())
            # The title bar must be on a connected monitor (a saved position from an
            # unplugged second screen would open the window where nobody sees it).
            if w <= sw and h <= sh - 40 and dialogs.point_on_a_monitor(x + 60, y + 12):
                self.geometry(saved)
                return
        w, h = min(1400, sw - 60), min(900, sh - 90)
        # size is scaled by CTk, the +x+y offset is not: convert it to real pixels
        x, y = max(0, round((sw - w) / 2 * scale)), max(0, round((sh - h) / 3 * scale))
        self.geometry(f"{w}x{h}+{x}+{y}")
        if sw < 1200 or sh < 760:
            self.after(50, lambda: self.state("zoomed"))

    def _bind_keys(self) -> None:
        def unless_typing(action):
            # Ctrl+Z / Ctrl+H / Ctrl+E mean undo-typing / backspace / end-of-line in a
            # text field; there they must not also open Undo run, History or Export.
            def handler(_e):
                if not isinstance(self.focus_get(), (tk.Entry, tk.Text)):
                    action()
            return handler

        self.bind("<F5>", lambda _e: self.start_scan())
        self.bind("<Control-f>", lambda _e: self.filter_bar.focus_search())
        self.bind("<Control-Return>", lambda _e: self.apply())
        self.bind("<Control-z>", unless_typing(self.undo_run))
        self.bind("<Control-e>", unless_typing(self.export_plan))
        self.bind("<Escape>", lambda _e: self.cancel_task())
        self.bind("<Control-h>", unless_typing(self.show_history))
        self.bind("<Control-comma>", lambda _e: self.show_settings())

    def _can_act(self) -> bool:
        """Nothing running and no dialog open. Until a dialog's grab takes effect a
        second click/shortcut still reaches this window; it must not act twice."""
        return self.busy is None and not self._modal_open

    def _after_modals(self, fn) -> None:
        """Run ``fn`` (which shows a dialog) once no other dialog is open.

        Background results can arrive while e.g. History is open (it may be opened
        during a scan); stacking a dialog over it would also make follow-up actions
        such as "Open Settings" be refused, because a modal is still open.
        """
        if self._modal_open and not self._closing:
            self.after(250, lambda: self._after_modals(fn))
        else:
            fn()

    def _flush_validation(self) -> None:
        """Run a folder check still waiting on its typing delay, so actions never
        use a preview the user has already invalidated by editing a path."""
        if self._validate_after:
            self.after_cancel(self._validate_after)
            self._validate_now()

    # ================================================================== #
    # validation and state
    # ================================================================== #
    def _schedule_validate(self) -> None:
        if self._validate_after:
            self.after_cancel(self._validate_after)
        self._validate_after = self.after(300, self._validate_now)

    def _validate_now(self) -> None:
        self._validate_after = None
        src, dst = self.source_picker.get(), self.dest_picker.get()
        result = validate_folders(src, dst, self.current_mode())
        if result.errors:
            self.validation.configure(text="✕ " + result.errors[0], text_color=theme.DANGER)
        elif result.warnings:
            self.validation.configure(text="⚠ " + result.warnings[0], text_color=theme.AMBER)
        else:
            self.validation.configure(text="✓ Ready to scan", text_color=theme.SUCCESS)
        self._folders_ok = result.ok
        s = self.session
        # Compare normalised paths: "…\src\" and "…\src" are the same folder.
        if s is not None and not s.applied and (
                not src or not dst
                or norm_key(clean_folder_input(src)) != norm_key(s.source)
                or norm_key(clean_folder_input(dst)) != norm_key(s.dest)):
            self._discard_session("Folders changed — press Scan to build a new preview.")
        self._update_footer()

    def current_mode(self) -> str:
        return "move" if self.mode_var.get() == "Move" else "copy"

    def _subfolders_changed(self) -> None:
        # The preview was built with the other value; applying it would not match
        # what the checkbox now says, so it must be rebuilt.
        s = self.session
        if s is not None and not s.applied and \
                bool(self.subfolders_var.get()) != self.settings.include_subfolders:
            self._discard_session("“Include subfolders” changed — press Scan to build a "
                                  "new preview.")

    def _mode_changed(self, _value=None) -> None:
        if self.session is not None:
            self.session.mode = self.current_mode()
        self._validate_now()

    def _set_busy(self, task: Optional[str]) -> None:
        self.busy = task
        enabled = task is None
        theme.set_primary_enabled(self.scan_btn, enabled)
        for w in (self.settings_btn, self.subfolders_cb, self.mode_btn):
            w.configure(state="normal" if enabled else "disabled")
        self._refresh_undo_button()
        self.source_picker.set_enabled(enabled)
        self.dest_picker.set_enabled(enabled)
        live = self.session is not None and not self.session.applied
        self.filter_bar.set_enabled(enabled and live)
        self._update_footer()

    def _refresh_undo_button(self) -> None:
        try:
            undoable = self.busy is None and self.history.latest_undoable() is not None
        except Exception:  # noqa: BLE001 - a broken history file must not break the UI
            undoable = False
        self.undo_btn.configure(state="normal" if undoable else "disabled")

    def _update_footer(self) -> None:
        s = self.session
        if s is None or s.applied:
            if self.busy is None and self.stepper.current not in (4,):
                self.stepper.set_step(1 if self._folders_ok else 0)
            self.summary.configure(text="No preview yet — nothing will change until you "
                                        "scan, review and apply." if s is None
                                   else "✓ Run complete. Scan again to organise more files.")
            theme.set_primary_enabled(self.apply_btn, False, text="Apply  ▶")
            self.export_btn.configure(state="disabled")
            return
        summ = s.summary()
        self.summary.configure(text=summ.text())
        verb = "Move" if self.current_mode() == "move" else "Copy"
        can_apply = self.busy is None and summ.selected > 0
        theme.set_primary_enabled(self.apply_btn, can_apply,
                                  text=f"{verb} {summ.selected:,} files  ▶" if summ.selected
                                  else "Apply  ▶")
        self.export_btn.configure(state="normal" if self.busy is None else "disabled")
        if self.busy is None:
            self.stepper.set_step(2)

    def _discard_session(self, message: str) -> None:
        self.session = None
        self.tree.load(None)
        self.tree.show_empty(message)
        self.pane.show_nothing()
        self.filter_bar.set_counts(Counter())
        self.filter_bar.set_enabled(False)

    # ================================================================== #
    # scan
    # ================================================================== #
    def start_scan(self) -> None:
        if not self._can_act():
            return
        self._validate_now()
        src, dst = self.source_picker.get(), self.dest_picker.get()
        result = validate_folders(src, dst, self.current_mode())
        if not result.ok:
            self.toast.show(result.errors[0], "error")
            return
        src, dst = clean_folder_input(src), clean_folder_input(dst)  # as validated
        self.settings.source, self.settings.dest = src, dst
        self.settings.include_subfolders = bool(self.subfolders_var.get())
        self.settings.mode = self.current_mode()
        self.settings_store.save(self.settings)

        self.session = None
        self.tree.load(None)
        self.tree.show_empty("Scanning…\n\nYou can keep using the window. Press Esc to cancel.")
        self.pane.show_nothing()
        self.filter_bar.reset()
        self.cancel_event = threading.Event()
        self._task_started = time.monotonic()
        self._set_busy("scan")
        self.stepper.set_step(1)
        self.progress.start("Scanning folders…", indeterminate=True)
        threading.Thread(target=self._scan_worker, name="scan", daemon=True,
                         args=(src, dst, self.current_mode(), self.cancel_event)).start()

    def _scan_worker(self, src: str, dst: str, mode: str, cancel: threading.Event) -> None:
        q = self.queue
        try:
            settings = self.settings
            scan = Scanner(settings).scan(
                src, dst, cancel, progress=lambda n, folder: q.put(("scan_progress", n, folder)))
            if scan.cancelled or cancel.is_set():
                q.put(("scan_cancelled",))
                return
            analyzer = ImageAnalyzer(settings.ocr_engine, settings.tesseract_path,
                                     settings.threshold, self.cache)
            images = sum(1 for i in scan.items if i.ext in config.IMAGE_EXT)
            q.put(("analyze_start", len(scan.items), images))
            entries = Classifier(settings, analyzer).classify(
                scan.items, cancel,
                progress=lambda d, t, name: q.put(("analyze_progress", d, t, name)))
            if cancel.is_set():
                q.put(("scan_cancelled",))
                return
            q.put(("plan_start",))
            planner = Planner(dst, settings)
            session = ReviewSession(settings, src, dst, mode, entries, scan, planner,
                                    analyzer.ocr_name)
            session.replan(cancel)
            if cancel.is_set():
                q.put(("scan_cancelled",))
                return
            q.put(("scan_done", session, analyzer.ocr_notice))
        except Exception as exc:  # noqa: BLE001 - report every failure to the user
            log.exception("Scan failed")
            q.put(("task_error", "scan", str(exc)))

    def _on_scan_done(self, session: ReviewSession, ocr_notice: Optional[str]) -> None:
        self._set_busy(None)
        self.session = session
        elapsed = time.monotonic() - self._task_started
        self.filter_bar.set_counts(session.category_counts())
        self.filter_bar.set_enabled(True)
        session.filters = Filters()
        self.tree.load(session, preserve=False)
        self.pane.show_nothing()
        n = len(session.entries)
        ocr = {"tesseract": "Tesseract OCR", "easyocr": "EasyOCR"}.get(session.ocr_name,
                                                                    "heuristics only")
        skipped = session.scan.skipped
        skip_txt = ""
        if skipped:
            top = ", ".join(f"{v} {k}" for k, v in skipped.most_common(3))
            skip_txt = f" · skipped: {top}"
        self.progress.idle(f"Scanned {n:,} files in {format_duration(elapsed)} · "
                           f"photos: {ocr}{skip_txt}")
        self._update_footer()
        if n:
            self.toast.show(f"Preview ready: {n:,} files. Review, then press Apply.", "success")
        if session.scan.errors:
            log.warning("Scan errors: %s", session.scan.errors[:20])
        if ocr_notice and self.settings.ocr_engine != "none" and \
                not self.settings.tesseract_notice_shown:
            self.settings.tesseract_notice_shown = True
            self.settings_store.save(self.settings)

            def notice() -> None:
                choice = dialogs.ask(self, "OCR is not available", ocr_notice,
                                     [("Open Settings", "settings", "neutral"),
                                      ("OK", "ok", "primary")], kind="info",
                                     detail=TESSERACT_HELP if "Tesseract" in ocr_notice
                                     else "")
                if choice == "settings":
                    self.show_settings()
            self._after_modals(notice)

    # ================================================================== #
    # review actions (called by the tree / pane / filter bar)
    # ================================================================== #
    def _after_change(self, structural: bool) -> None:
        if self.session is None:
            return
        self.session.replan()
        if structural:
            self.filter_bar.set_counts(self.session.category_counts())
            self.tree.load(self.session, preserve=True)
        else:
            self.tree.refresh()
        self.pane.refresh()
        self._update_footer()

    def set_checked(self, ids: list[int], value: bool) -> None:
        if self.session is None or self.busy:
            return
        if self.session.set_checked(ids, value):
            self._after_change(structural=False)

    def override(self, ids: list[int], category: str) -> None:
        if self.session is None or self.busy:
            return
        changed = self.session.override(ids, category)
        if changed:
            label = config.CATEGORY_BY_KEY[category].label
            self._after_change(structural=True)
            self.toast.show(f"Moved {len(changed):,} photo(s) to {label}.", "info", 2500)

    def reset_override(self, ids: list[int]) -> None:
        if self.session is not None and not self.busy and self.session.reset_override(ids):
            self._after_change(structural=True)

    def exclude_extension(self, ext: str, remember: bool) -> None:
        if self.session is None or self.busy:
            return
        changed = self.session.set_extension_included(ext, False)
        if remember:
            self._remember_ignore(extensions=[ext])
        self._after_change(structural=False)
        extra = " and added to the ignore list" if remember else ""
        self.toast.show(f"Excluded {len(changed):,} .{ext} files{extra}.", "info")

    def exclude_folder(self, rel_dir: str, remember: bool) -> None:
        if self.session is None or self.busy:
            return
        changed = self.session.set_folder_included(rel_dir, False)
        if remember and rel_dir:
            self._remember_ignore(folders=[os.path.join(self.session.source, rel_dir)])
        self._after_change(structural=False)
        name = rel_dir or "the top folder"
        extra = " and added to the ignore list" if remember else ""
        self.toast.show(f"Excluded {len(changed):,} files in “{name}”{extra}.", "info")

    def _remember_ignore(self, extensions=(), folders=()) -> None:
        ig = self.settings.ignore
        for e in extensions:
            if e not in ig.extensions:
                ig.extensions.append(e)
        for f in folders:
            if f not in ig.folders:
                ig.folders.append(f)
        self.settings_store.save(self.settings)

    def _filters_changed(self) -> None:
        if self.session is None or self.session.applied:
            return
        fb = self.filter_bar
        self.session.filters = Filters(text=fb.text, hidden_categories=set(fb.hidden),
                                       low_confidence_only=fb.low_confidence_only)
        self.tree.load(self.session, preserve=True)

    def show_extensions(self) -> None:
        if not self._can_act():
            return
        self._flush_validation()
        s = self.session
        if s is None or s.applied:
            return
        res = dialogs.ExtensionDialog(self, s.extension_counts()).show()
        if not res or self.session is not s or s.applied or not self._can_act():
            return
        changed, remember = res
        for ext, included in changed.items():
            s.set_extension_included(ext, included)
        if remember:
            self._remember_ignore(extensions=[e for e, inc in changed.items() if not inc and e])
        if changed:
            self._after_change(structural=False)

    def on_tree_selection(self, entries: list[PlanEntry], single: Optional[PlanEntry],
                          iids: list[str]) -> None:
        if single is not None:
            self.pane.show_entry(single)
        elif entries:
            title = (self.tree.tree.item(iids[0], "text").strip() if len(iids) == 1
                     else f"{len(iids):,} items selected")
            self.pane.show_group(entries, title)
        else:
            self.pane.show_nothing()

    def open_file(self, path: str) -> None:
        try:
            os.startfile(plain_path(path))  # type: ignore[attr-defined]
        except (OSError, AttributeError) as exc:
            self.toast.show(f"Could not open the file: {exc}", "error")

    def reveal(self, path: str) -> None:
        try:
            reveal_file(path)
        except OSError as exc:
            self.toast.show(f"Could not open Explorer: {exc}", "error")

    def export_plan(self) -> None:
        if not self._can_act():
            return
        self._flush_validation()
        if self.session is None or self.session.applied:
            return
        name = f"organize_plan_{datetime.now():%Y%m%d_%H%M}.csv"
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv",
                                            initialfile=name, title="Export plan",
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            n = self.session.export_csv(path)
            self.toast.show(f"Exported {n:,} rows to {os.path.basename(path)}.", "success")
        except (OSError, ValueError) as exc:     # ValueError: e.g. an encoding problem
            dialogs.message(self, "Export failed", str(exc), "error")

    # ================================================================== #
    # thumbnails
    # ================================================================== #
    def request_thumbnail(self, entry: PlanEntry) -> None:
        key = (entry.item.path, entry.item.mtime_ns, theme.is_dark())
        self._thumb_wanted = key
        if key in self.thumb_cache:
            self.thumb_cache.move_to_end(key)
            self.pane.set_thumbnail(entry.id, self.thumb_cache[key], key)
            return
        item, eid = entry.item, entry.id
        self.thumb_pool.submit(self._thumb_worker, eid, key, item.path, item.ext)

    def _thumb_worker(self, eid: int, key: tuple, path: str, ext: str) -> None:
        if key != getattr(self, "_thumb_wanted", key):
            return      # the user has moved on (arrowing through rows): skip stale work
        img: Optional[Image.Image] = None
        try:
            if ext in config.IMAGE_EXT or ext in config.RAW_EXT:
                with Image.open(long_path(path)) as im:
                    im.draft("RGB", (700, 700))
                    im = ImageOps.exif_transpose(im) or im
                    if im.mode in ("RGBA", "LA", "P", "PA"):
                        im = im.convert("RGBA")
                        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
                        bg.alpha_composite(im)
                        im = bg
                    im = im.convert("RGB")
                    im.thumbnail((640, 640))
                    img = im.copy()
            elif ext in config.VIDEO_EXT:
                img = self._video_frame(path)
        except Exception as exc:  # noqa: BLE001 - previews are best effort
            log.debug("thumbnail failed for %s: %s", path, exc)
        if img is None:
            kind = ("video" if ext in config.VIDEO_EXT else
                    "document" if ext in config.DOCUMENT_EXT else
                    "audio" if ext in config.AUDIO_EXT else "other")
            img = theme.placeholder_image(kind, ext)
        self.queue.put(("thumb", eid, key, img))

    @staticmethod
    def _video_frame(path: str) -> Optional[Image.Image]:
        try:
            import cv2
        except ImportError:
            return None
        cap = cv2.VideoCapture(plain_path(path))
        try:
            if not cap.isOpened():
                return None
            frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
            if frames > 10:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(frames * 0.1))
            ok, frame = cap.read()
            if not ok or frame is None:
                return None
            img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            img.thumbnail((640, 640))
            return img
        finally:
            cap.release()

    # ================================================================== #
    # apply
    # ================================================================== #
    def apply(self) -> None:
        if not self._can_act():
            return
        self._flush_validation()            # may discard a preview for edited paths
        s = self.session
        if s is None or s.applied:
            return
        mode = self.current_mode()
        s.mode = mode
        v = validate_folders(s.source, s.dest, mode, probe_write=True)
        if not v.ok:
            dialogs.message(self, "Cannot apply", v.errors[0], "error")
            return
        # Re-read the destination right before applying, then re-resolve names.
        s.planner.refresh()
        s.replan()
        runnable = s.runnable()
        if not runnable:
            self._update_footer()
            return
        warnings = space_warnings(runnable, mode, s.dest)
        ok = dialogs.ConfirmApplyDialog(self, s.summary(), mode, s.dest, warnings,
                                        source=s.source).show()
        # Re-check: while the dialog was open the preview may have been replaced.
        if not ok or self.session is not s or s.applied or not self._can_act():
            return
        if self.current_mode() != mode:
            self.toast.show("The mode changed — press Apply again to confirm.", "info")
            return
        self.cancel_event = threading.Event()
        self._task_started = time.monotonic()
        self._set_busy("apply")
        self.stepper.set_step(3)
        self.tree.load(s, preserve=True)
        self.progress.start("Starting…")
        threading.Thread(target=self._apply_worker, name="apply", daemon=True,
                         args=(runnable, mode, s.source, s.dest, self.cancel_event)).start()

    def _apply_worker(self, entries, mode, src, dst, cancel) -> None:
        try:
            ex = Executor(self.history, self.settings.history_limit)
            res = ex.run(entries, mode, src, dst, cancel,
                         progress=lambda p: self.queue.put(("apply_progress", p)))
            self.queue.put(("apply_done", res, mode))
        except Exception as exc:  # noqa: BLE001
            log.exception("Apply failed")
            self.queue.put(("task_error", "apply", str(exc)))

    def _on_apply_progress(self, p: Progress) -> None:
        eta = f" · ETA {format_duration(p.eta)}" if p.eta is not None else ""
        text = (f"{p.fraction * 100:.0f}% · {p.files_done:,}/{p.files_total:,} files · "
                f"{format_size(p.bytes_done)} of {format_size(p.bytes_total)}{eta}"
                + (f" · {p.current}" if p.current else ""))
        self.progress.update_progress(p.fraction, text)

    def _on_apply_done(self, res: ExecutionResult, mode: str) -> None:
        self._last_result = res
        if self.session is not None:
            self.session.applied = True
        self._set_busy(None)
        self.stepper.set_step(4)
        verb = "moved" if mode == "move" else "copied"
        self.progress.idle(f"Last run: {res.done:,} files {verb}, "
                           f"{len(res.errors):,} skipped or failed ({res.status}).")
        self.tree.load(None)
        self.tree.show_empty(f"✓ Done — {res.done:,} files {verb}.\n\nScan again to organise "
                             "more, or undo this run from History.")
        self.pane.show_nothing()
        self.filter_bar.set_counts(Counter())
        self.filter_bar.set_enabled(False)
        self._update_footer()
        if self._closing:
            self._finalize_close()
            return

        def result() -> None:
            choice = dialogs.ResultDialog(self, res, mode).show()
            if choice == "open":
                try:
                    open_folder(self.settings.dest)
                except OSError as exc:
                    self.toast.show(str(exc), "error")
            elif choice == "undo":
                self.undo_run()
        self._after_modals(result)

    # ================================================================== #
    # undo
    # ================================================================== #
    def undo_run(self, run: Optional[RunRecord] = None, confirm: bool = True) -> None:
        if not self._can_act():
            return
        run = run or self.history.latest_undoable()
        if run is None:
            dialogs.message(self, "Nothing to undo", "There is no run that can be undone.")
            return
        if confirm:
            what = (f"move {run.file_count:,} files back to their original folders"
                    if run.mode == "move" else
                    f"delete the {run.file_count:,} copies it created (originals are untouched)")
            started = run.started.replace("T", " ")
            ok = dialogs.ask(self, "Undo run", f"Undo the run from {started}?",
                             [("Cancel", False, "neutral"), ("Undo", True, "danger")],
                             kind="warning", detail=f"This will {what}.\n"
                                                    f"{run.source_root}  →  {run.dest_root}")
            if not ok or not self._can_act():
                return
        self.cancel_event = threading.Event()
        self._set_busy("undo")
        self.progress.start("Checking files…", indeterminate=True)
        threading.Thread(target=self._undo_inspect_worker, args=(run.run_id,),
                         name="undo", daemon=True).start()

    def _undo_inspect_worker(self, run_id: str) -> None:
        try:
            full = self.history.load_run(run_id)
            if full is None:
                self.queue.put(("task_error", "undo", "The run record could not be found."))
                return
            self.queue.put(("undo_inspected", full, self.history.find_modified_copies(full)))
        except Exception as exc:  # noqa: BLE001
            log.exception("Undo inspection failed")
            self.queue.put(("task_error", "undo", str(exc)))

    def _on_undo_inspected(self, run: RunRecord, modified: list) -> None:
        # Its prompt must not stack over e.g. History; the checks below run when
        # it actually goes ahead, so a cancel or quit in the meantime still counts.
        self._after_modals(lambda: self._continue_undo(run, modified))

    def _continue_undo(self, run: RunRecord, modified: list) -> None:
        if self._closing or (self.cancel_event is not None and self.cancel_event.is_set()):
            # The user quit (or pressed Esc) while the files were being checked:
            # nothing has been changed yet, so stop here without asking anything.
            self._set_busy(None)
            self.progress.idle("Undo cancelled.")
            if self._closing:
                self._finalize_close()
            return
        delete_modified = False
        if modified:
            items = [(m.new_path, self.history.copy_concern(m) or "changed") for m in modified]
            choice = dialogs.ModifiedCopiesDialog(self, items).show()
            if choice is None:
                self._set_busy(None)
                self.progress.idle("Undo cancelled.")
                return
            delete_modified = choice == "delete"
        self.progress.start("Undoing…")
        cancel = self.cancel_event or threading.Event()
        threading.Thread(target=self._undo_worker, args=(run, delete_modified, cancel),
                         name="undo", daemon=True).start()

    def _undo_worker(self, run: RunRecord, delete_modified: bool,
                     cancel: threading.Event) -> None:
        try:
            res = self.history.undo(
                run, delete_modified, cancel,
                progress=lambda d, t, n: self.queue.put(("undo_progress", d, t, n)))
            self.queue.put(("undo_done", res))
        except Exception as exc:  # noqa: BLE001
            log.exception("Undo failed")
            self.queue.put(("task_error", "undo", str(exc)))

    def _on_undo_done(self, res) -> None:
        self._set_busy(None)
        self.progress.idle(f"Undo: {res.summary()}.")
        if self.session is not None:
            self._discard_session("Undo finished. Press Scan to build a fresh preview.")
        else:
            self.tree.show_empty("Undo finished. Press Scan to build a fresh preview.")
        self.stepper.set_step(1 if self._folders_ok else 0)
        self._update_footer()
        if self._closing:
            self._finalize_close()
            return
        self._after_modals(lambda: dialogs.show_undo_result(self, res))

    # ================================================================== #
    # dialogs
    # ================================================================== #
    def show_history(self) -> None:
        if self._modal_open:
            return
        run = open_history(self, self.history, busy=self.busy is not None)
        if run is not None:
            self.undo_run(run)

    def show_settings(self) -> None:
        if not self._can_act():
            return
        res = open_settings(self, self.settings, self.cache.clear,
                            lambda: open_folder(str(config.app_data_dir())))
        if not res or not self._can_act():
            return
        _action, new = res
        old = self.settings
        rescan_needed = (
            old.optional_categories != new.optional_categories
            or old.skip_hidden != new.skip_hidden
            or (old.ignore.extensions, old.ignore.folders, old.ignore.patterns)
            != (new.ignore.extensions, new.ignore.folders, new.ignore.patterns)
            or old.ocr_engine != new.ocr_engine or old.tesseract_path != new.tesseract_path)
        replan_needed = (old.preserve_structure != new.preserve_structure
                         or old.skip_duplicates != new.skip_duplicates)
        others_changed = old.organize_others != new.organize_others
        threshold_changed = old.threshold != new.threshold
        # Update in place so the session/planner keep pointing at the live settings.
        for field_name in new.__dataclass_fields__:
            setattr(old, field_name, copy.deepcopy(getattr(new, field_name)))
        if _action == "reset":
            self.theme_var.set(old.theme)
        self.settings_store.save(old)
        s = self.session
        if s is not None and not s.applied:
            # s.settings is the same object as self.settings, already updated above.
            relabelled = s.set_threshold(old.threshold) if threshold_changed else set()
            others = s.set_organize_others(old.organize_others) if others_changed else set()
            # A new threshold changes which photos count as low confidence even when
            # none changes category, so the tree (and its filter) must be rebuilt.
            self._after_change(structural=bool(relabelled or others or replan_needed
                                               or threshold_changed))
            if rescan_needed:
                self.toast.show("Some changes apply to the next scan. Press Scan to refresh.",
                                "info", 5000)
        else:
            self.toast.show("Settings saved.", "success", 2000)

    # ================================================================== #
    # task control, polling
    # ================================================================== #
    def cancel_task(self) -> None:
        if self.busy and self.cancel_event is not None and not self.cancel_event.is_set():
            self.cancel_event.set()
            self.progress.cancelling()

    def _poll(self) -> None:
        self._poll_count += 1
        if self._poll_count % 50 == 0:           # ~every 2 s
            gc.collect(1)
        if self._poll_count % 750 == 0:          # ~every 30 s
            gc.collect()
        try:
            latest_progress: dict[str, tuple] = {}
            for _ in range(500):
                try:
                    msg = self.queue.get_nowait()
                except queue.Empty:
                    break
                kind = msg[0]
                if kind in ("scan_progress", "analyze_progress", "apply_progress",
                            "undo_progress"):
                    latest_progress[kind] = msg      # only the newest one matters
                    continue
                # Keep ordering: progress that arrived before this message goes first,
                # so a stale progress update never overwrites a "done" status.
                for pending in latest_progress.values():
                    self._dispatch(pending)
                latest_progress.clear()
                self._dispatch(msg)
            for msg in latest_progress.values():
                self._dispatch(msg)
        except Exception:  # noqa: BLE001 - never let the poll loop die
            log.exception("UI update failed")
        finally:
            if not self._closing or self.busy:
                try:
                    self.after(POLL_MS, self._poll)
                except tk.TclError:
                    pass

    def _dispatch(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "scan_progress":
            _, n, folder = msg
            self.progress.update_progress(None, f"Scanning… {n:,} files found"
                                                + (f" · {folder}" if folder else ""))
        elif kind == "analyze_start":
            _, total, images = msg
            if images:
                self.progress.update_progress(0.0, f"Found {total:,} files · analysing "
                                                   f"{images:,} photos…")
            else:
                self.progress.update_progress(None, f"Found {total:,} files · building plan…")
        elif kind == "analyze_progress":
            _, done, total, name = msg
            elapsed = time.monotonic() - self._task_started
            self.progress.update_progress(done / total if total else 1.0,
                                          f"Analysing photos {done:,}/{total:,}"
                                          + (f" · {name}" if name else "")
                                          + f" · {format_duration(elapsed)}")
        elif kind == "plan_start":
            self.progress.update_progress(None, "Building the plan and checking name clashes…")
        elif kind == "scan_done":
            self._on_scan_done(msg[1], msg[2])
        elif kind == "scan_cancelled":
            self._set_busy(None)
            self.progress.idle("Scan cancelled.")
            self.tree.show_empty("Scan cancelled.\n\nPress Scan to try again.")
            self._update_footer()
        elif kind == "apply_progress":
            self._on_apply_progress(msg[1])
        elif kind == "apply_done":
            self._on_apply_done(msg[1], msg[2])
        elif kind == "undo_inspected":
            self._on_undo_inspected(msg[1], msg[2])
        elif kind == "undo_progress":
            _, done, total, name = msg
            self.progress.update_progress(done / total if total else 1.0,
                                          f"Undoing {done:,}/{total:,} · {name}")
        elif kind == "undo_done":
            self._on_undo_done(msg[1])
        elif kind == "thumb":
            _, eid, key, img = msg
            self.thumb_cache[key] = img
            while len(self.thumb_cache) > THUMB_CACHE_SIZE:
                self.thumb_cache.popitem(last=False)
            self.pane.set_thumbnail(eid, img, key)
        elif kind == "task_error":
            _, task, text = msg
            self._set_busy(None)
            self.progress.idle(f"{task.capitalize()} failed.")
            if task == "scan":
                self.tree.show_empty("The scan failed. See the details and try again.")
            if task == "apply" and self.session is not None:
                # Some files may already be organised: this preview is stale, and
                # applying it again would duplicate them. Whatever was done is in
                # History and can be undone there.
                self.session.applied = True
                self._discard_session("The run stopped with an error. Anything it did is "
                                      "in History and can be undone there.\n\n"
                                      "Press Scan to build a fresh preview.")
                self._update_footer()
            if self._closing:
                # The user already chose "Stop and quit"; the poll loop ends once
                # nothing is busy, so finish closing now (the error is in app.log).
                self._finalize_close()
                return
            summary = ("The run stopped. Files already processed are recorded in History "
                       "and can be undone there." if task == "apply" else
                       "Something went wrong. No further changes were made.")
            self._after_modals(lambda: dialogs.message(
                self, f"{task.capitalize()} failed", summary, "error",
                detail=f"{text}\n\nDetails are in app.log ({config.app_data_dir()})."))

    # ================================================================== #
    # theme / close
    # ================================================================== #
    def _set_theme(self, value: str) -> None:
        self.settings.theme = value
        self.settings_store.save(self.settings)
        ctk.set_appearance_mode(value)

    def _on_appearance_mode(self, _mode: str = "") -> None:
        self.after_idle(self._restyle)

    def _restyle(self) -> None:
        theme.style_treeview(self, self.scaling)
        self.icons.clear()
        self.tree.refresh_icons()
        self.thumb_cache.clear()
        if self.pane.entry is not None:
            self.pane.refresh()

    def _on_close(self) -> None:
        try:
            grab = self.grab_current()
        except tk.TclError:
            grab = None
        if grab is not None and grab.winfo_toplevel() is not self:
            # A modal dialog is open; let the user finish it first.
            grab.winfo_toplevel().lift()
            grab.winfo_toplevel().bell()
            return
        if self.busy in ("apply", "undo"):
            ok = dialogs.ask(self, "A run is in progress",
                             "Stop after the current file and quit?",
                             [("Keep running", False, "neutral"),
                              ("Stop and quit", True, "danger")], kind="warning",
                             detail="Everything done so far stays recorded and can be undone.")
            if not ok:
                return
            self._closing = True
            self.cancel_task()
            return
        if self.cancel_event is not None:
            self.cancel_event.set()
        self._finalize_close()

    def _finalize_close(self) -> None:
        try:
            if self.state() == "normal":
                self.settings.window_geometry = self.geometry()
            self.settings.source = self.source_picker.get()
            self.settings.dest = self.dest_picker.get()
            self.settings.include_subfolders = bool(self.subfolders_var.get())
            self.settings.mode = self.current_mode()
            self.settings_store.save(self.settings)
        except tk.TclError:
            pass
        try:
            ctk.AppearanceModeTracker.remove(self._on_appearance_mode)
        except (ValueError, AttributeError):
            pass
        self.thumb_pool.shutdown(wait=False, cancel_futures=True)
        self.cache.close()
        self.destroy()
