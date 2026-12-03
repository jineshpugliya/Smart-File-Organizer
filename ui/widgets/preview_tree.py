"""Checkable, lazily-populated review tree: Category -> source folder -> files.

All check states live in :class:`core.session.ReviewSession`; this widget only
renders them. Category nodes are inserted up front, folder and file rows only
when a node is expanded (large folders are filled in small ``after()`` batches),
so 50,000 files never block the UI.
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING, Optional

import customtkinter as ctk

from core import config
from core.models import PlanEntry
from core.session import ReviewSession
from core.utils import format_mtime, format_size
from ui import theme

if TYPE_CHECKING:  # pragma: no cover
    from ui.app_window import App

BATCH = 400
COLUMNS = (
    ("folder", "Original folder", 130, True),
    ("size", "Size", 75, False),
    ("date", "Modified", 118, False),
    ("dest", "Destination", 230, True),
    ("conf", "Confidence / reason", 300, True),
)
SORT_KEYS = {
    "#0": lambda e: e.item.name.lower(),
    "folder": lambda e: e.item.folder.lower(),
    "size": lambda e: e.item.size,
    "date": lambda e: e.item.mtime_ns,
    "dest": lambda e: (e.dest_path or "").lower(),
    "conf": lambda e: (e.analysis.score if e.analysis and e.analysis.score is not None else -1),
}


class PreviewTree(ctk.CTkFrame):
    def __init__(self, master, app: "App", **kw) -> None:
        super().__init__(master, fg_color=theme.SURFACE, corner_radius=theme.RADIUS, **kw)
        self.app = app
        self.session: Optional[ReviewSession] = None
        self.icons = None
        self._groups: dict = {}
        self._cat_nodes: dict[str, str] = {}
        self._folder_nodes: dict[tuple[str, str], str] = {}
        self._folder_info: dict[str, tuple[str, str]] = {}
        self._file_rows: set[int] = set()
        self._row_cache: dict[int, tuple] = {}
        self._row_job: Optional[str] = None
        self._static_cache: dict[int, tuple[str, str, str]] = {}
        self._pending_batches: dict[str, str] = {}
        self._sort_col = "#0"
        self._sort_desc = False
        self._menu: Optional[tk.Menu] = None

        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(self, columns=[c[0] for c in COLUMNS], show="tree headings",
                                 selectmode="extended", style="SFO.Treeview")
        self.tree.heading("#0", text="Name", anchor="w", command=lambda: self._sort("#0"))
        self.tree.column("#0", width=270, minwidth=160, stretch=True)
        for key, title, width, stretch in COLUMNS:
            self.tree.heading(key, text=title, anchor="w", command=lambda k=key: self._sort(k))
            self.tree.column(key, width=width, minwidth=60, stretch=stretch,
                             anchor="e" if key == "size" else "w")
        vsb = ctk.CTkScrollbar(self, command=self.tree.yview)
        hsb = ctk.CTkScrollbar(self, command=self.tree.xview, orientation="horizontal")
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=(6, 0))
        vsb.grid(row=0, column=1, sticky="ns", pady=6)
        hsb.grid(row=1, column=0, sticky="ew", padx=6)

        self.empty = ctk.CTkLabel(self, text="", font=theme.font(15), justify="center",
                                  text_color=theme.TEXT_MUTED)
        self.show_empty("📂\n\nPick a source and a destination folder,\nthen press Scan "
                        "to see a preview.\n\nNothing is changed on disk until you click Apply.")

        t = self.tree
        t.bind("<<TreeviewOpen>>", self._on_open)
        t.bind("<<TreeviewSelect>>", self._on_select)
        t.bind("<Button-1>", self._on_click)
        t.bind("<Double-1>", self._on_double)
        t.bind("<Button-3>", self._on_right_click)
        t.bind("<space>", self._on_space)
        t.bind("<Delete>", self._on_delete)
        t.bind("<Shift-F10>", self._on_menu_key)
        t.bind("<App>", self._on_menu_key)
        t.bind("<Control-a>", self._select_all)
        self.apply_style()

    # ------------------------------------------------------------------ #
    # styling
    # ------------------------------------------------------------------ #
    def apply_style(self) -> None:
        muted = theme.pick(theme.TEXT_MUTED)
        self.tree.tag_configure("group", font=(theme.FONT, 10, "bold"))
        self.tree.tag_configure("lowconf", foreground=theme.AMBER)
        self.tree.tag_configure("review", foreground=muted)
        self.tree.tag_configure("excluded", foreground=muted)
        self.tree.tag_configure("dup", foreground=muted)
        self.tree.tag_configure("renamed", foreground=theme.ACCENT)

    def show_empty(self, text: str) -> None:
        self.empty.configure(text=text)
        self.empty.place(relx=0.5, rely=0.45, anchor="center")

    def hide_empty(self) -> None:
        self.empty.place_forget()

    # ------------------------------------------------------------------ #
    # loading
    # ------------------------------------------------------------------ #
    def clear(self) -> None:
        for after_id in self._pending_batches.values():
            try:
                self.after_cancel(after_id)
            except tk.TclError:
                pass
        self._pending_batches.clear()
        self._cancel_row_job()
        self.tree.delete(*self.tree.get_children())
        self._cat_nodes.clear()
        self._folder_nodes.clear()
        self._folder_info.clear()
        self._file_rows.clear()
        self._row_cache.clear()

    def load(self, session: Optional[ReviewSession], preserve: bool = True) -> None:
        open_keys: set = set()
        selection: list[str] = []
        yview = (0.0, 0.0)
        if preserve and self.session is session and session is not None:
            open_keys = {k for k, iid in self._cat_nodes.items() if self._is_open(iid)}
            open_keys |= {k for k, iid in self._folder_nodes.items() if self._is_open(iid)}
            selection = list(self.tree.selection())
            yview = self.tree.yview()
        first_load = self.session is not session
        if first_load:
            self._static_cache.clear()
        self.session = session
        self.clear()
        if session is None:
            return
        self._groups = session.groups()
        if not self._groups:
            self.show_empty("No files match the current filters."
                            if session.filters.active else "No files found in the source folder.")
            return
        self.hide_empty()
        for cat_key, folders in self._groups.items():
            iid = f"c|{cat_key}"
            self._cat_nodes[cat_key] = iid
            entries = [e for lst in folders.values() for e in lst]
            cat = config.CATEGORY_BY_KEY[cat_key]
            self.tree.insert("", "end", iid=iid, text=f"  {cat.label}   ({len(entries):,})",
                             image=self._icon(session.check_state(entries), color=cat.color),
                             values=("", format_size(sum(e.item.size for e in entries)), "",
                                     cat.dest.replace("/", os.sep) + os.sep, ""),
                             tags=("group",))
            self.tree.insert(iid, "end", iid=f"{iid}|dummy", text="")
            if first_load or not preserve or cat_key in open_keys:
                self.tree.item(iid, open=True)
                self._populate_category(cat_key)
        for key in open_keys:
            if isinstance(key, tuple) and key in self._folder_nodes:
                iid = self._folder_nodes[key]
                self.tree.item(iid, open=True)
                self._populate_folder(iid)
        keep = [s for s in selection if self.tree.exists(s)]
        if keep:
            self.tree.selection_set(keep)
        if preserve:
            self.after_idle(lambda: self.tree.yview_moveto(yview[0]))

    def _is_open(self, iid: str) -> bool:
        try:
            return bool(self.tree.item(iid, "open"))
        except tk.TclError:
            return False

    def _icon(self, state: str, color: Optional[str] = None, glyph: Optional[str] = None):
        return self.icons.row_icon(state, color, glyph) if self.icons else ""

    def _populate_category(self, cat_key: str) -> None:
        cat_iid = self._cat_nodes[cat_key]
        dummy = f"{cat_iid}|dummy"
        if not self.tree.exists(dummy):
            return
        self.tree.delete(dummy)
        folders = self._groups.get(cat_key, {})
        assert self.session is not None
        for n, (rel_dir, entries) in enumerate(folders.items()):
            iid = f"d|{cat_key}|{n}"
            self._folder_nodes[(cat_key, rel_dir)] = iid
            self._folder_info[iid] = (cat_key, rel_dir)
            label = rel_dir if rel_dir else "(top folder)"
            self.tree.insert(cat_iid, "end", iid=iid, text=f"  {label}   ({len(entries):,})",
                             image=self._icon(self.session.check_state(entries), glyph="folder"),
                             values=("", format_size(sum(e.item.size for e in entries)), "",
                                     "", ""),
                             tags=("group",))
            self.tree.insert(iid, "end", iid=f"{iid}|dummy", text="")
        if len(folders) == 1:
            only = self._folder_nodes[(cat_key, next(iter(folders)))]
            self.tree.item(only, open=True)
            self._populate_folder(only)

    def _populate_folder(self, iid: str) -> None:
        dummy = f"{iid}|dummy"
        if not self.tree.exists(dummy):
            return
        self.tree.delete(dummy)
        cat_key, rel_dir = self._folder_info[iid]
        entries = list(self._groups.get(cat_key, {}).get(rel_dir, []))
        entries.sort(key=SORT_KEYS[self._sort_col], reverse=self._sort_desc)
        self._insert_batch(iid, entries, 0)

    def _insert_batch(self, parent: str, entries: list[PlanEntry], start: int) -> None:
        self._pending_batches.pop(parent, None)
        if not self.tree.exists(parent):
            return
        end = min(len(entries), start + BATCH)
        for e in entries[start:end]:
            iid = f"e|{e.id}"
            row = self._render(e)
            self.tree.insert(parent, "end", iid=iid, text="  " + e.item.name,
                             image=self._icon(row[0]), values=row[1], tags=row[2])
            self._file_rows.add(e.id)
            self._row_cache[e.id] = row
        if end < len(entries):
            self._pending_batches[parent] = self.after(
                1, lambda: self._insert_batch(parent, entries, end))

    # ------------------------------------------------------------------ #
    # row content
    # ------------------------------------------------------------------ #
    def _render(self, e: PlanEntry) -> tuple:
        """(check state, values, tags) for a file row."""
        return ("on" if e.checked else "off", self._values(e), self._tags(e))

    def _static(self, e: PlanEntry) -> tuple[str, str, str]:
        """Columns that never change for a file (cached: strftime is not free)."""
        s = self._static_cache.get(e.id)
        if s is None:
            date = format_mtime(e.item.mtime_ns)
            s = (e.item.rel_dir or "(top folder)", format_size(e.item.size), date)
            self._static_cache[e.id] = s
        return s

    def _values(self, e: PlanEntry) -> tuple:
        assert self.session is not None
        folder, size, date = self._static(e)
        if e.duplicate_of:
            dest = f"Skipped: duplicate of {os.path.basename(e.duplicate_of)}"
        elif not e.checked:
            dest = "Excluded (stays in place)"
        else:
            dest = self.session.relative_dest(e)
            if e.renamed:
                dest += "   (renamed)"
        return (folder, size, date, dest, self.conf_text(e))

    def conf_text(self, e: PlanEntry) -> str:
        a = e.analysis
        if a is None:
            return ""
        if e.overridden:
            return f"Manual · {a.reason}" if a.reason else "Manual"
        if a.score is None:
            return f"⚠ {a.reason}" if e.category == config.CAT_REVIEW else a.reason
        assert self.session is not None
        flag = "⚠ Low confidence · " if self.session.is_low_confidence(e) else ""
        ocr = " · OCR" if a.ocr_used else ""
        return f"{flag}{a.score:.2f}{ocr} · {a.reason}"

    def _tags(self, e: PlanEntry) -> tuple:
        assert self.session is not None
        if e.duplicate_of:
            return ("dup",)
        if not e.checked:
            return ("excluded",)
        if e.category == config.CAT_REVIEW:
            return ("review",)
        if self.session.is_low_confidence(e):
            return ("lowconf",)
        if e.renamed:
            return ("renamed",)
        return ()

    # ------------------------------------------------------------------ #
    # refresh after check changes / re-planning (no structural change)
    # ------------------------------------------------------------------ #
    def refresh(self, force: bool = False) -> None:
        s = self.session
        if s is None:
            return
        self._cancel_row_job()
        cache = self._row_cache
        changed: list[tuple[int, tuple]] = []
        for eid in list(self._file_rows):
            e = s.by_id.get(eid)
            if e is None:
                self._file_rows.discard(eid)
                continue
            row = self._render(e)
            if force or cache.get(eid) != row:   # unchanged rows skip the slow Tk call
                changed.append((eid, row))
        # Rows on screen update now; off-screen rows stream in small chunks so a
        # change affecting thousands of rows never freezes the window.
        visible = self._visible_file_ids()
        self._apply_rows([c for c in changed if c[0] in visible])
        self._apply_rows_chunked([c for c in changed if c[0] not in visible])
        for cat_key, iid in self._cat_nodes.items():
            entries = [e for lst in self._groups.get(cat_key, {}).values() for e in lst]
            self.tree.item(iid, image=self._icon(s.check_state(entries),
                                                 color=theme.category_color(cat_key)))
        for (cat_key, rel_dir), iid in self._folder_nodes.items():
            entries = self._groups.get(cat_key, {}).get(rel_dir, [])
            self.tree.item(iid, image=self._icon(s.check_state(entries), glyph="folder"))

    def _apply_rows(self, rows: list[tuple[int, tuple]]) -> None:
        for eid, row in rows:
            iid = f"e|{eid}"
            if not self.tree.exists(iid):
                self._file_rows.discard(eid)
                continue
            self.tree.item(iid, image=self._icon(row[0]), values=row[1], tags=row[2])
            self._row_cache[eid] = row

    def _apply_rows_chunked(self, rows: list[tuple[int, tuple]], start: int = 0) -> None:
        self._row_job = None
        end = min(len(rows), start + 300)
        self._apply_rows(rows[start:end])
        if end < len(rows):
            self._row_job = self.after(1, lambda: self._apply_rows_chunked(rows, end))

    def _cancel_row_job(self) -> None:
        if self._row_job is not None:
            try:
                self.after_cancel(self._row_job)
            except tk.TclError:
                pass
            self._row_job = None

    def _visible_file_ids(self) -> set[int]:
        """File rows currently on screen (walks displayed rows from the top)."""
        out: set[int] = set()
        iid = self.tree.identify_row(2)
        try:
            limit = max(10, self.tree.winfo_height() // max(1, int(30 * 0.8))) + 2
        except tk.TclError:
            limit = 60
        steps = 0
        while iid and steps < limit:
            if iid.startswith("e|"):
                out.add(int(iid[2:]))
            iid = self._next_displayed(iid)
            steps += 1
        return out

    def _next_displayed(self, iid: str) -> str:
        if self.tree.item(iid, "open"):
            kids = self.tree.get_children(iid)
            if kids:
                return kids[0]
        while iid:
            nxt = self.tree.next(iid)
            if nxt:
                return nxt
            iid = self.tree.parent(iid)
        return ""

    def refresh_icons(self) -> None:
        """Theme changed: regenerate every row image."""
        self.apply_style()
        self.refresh(force=True)

    # ------------------------------------------------------------------ #
    # helpers
    # ------------------------------------------------------------------ #
    def entries_for(self, iid: str) -> list[PlanEntry]:
        if self.session is None:
            return []
        if iid.startswith("e|"):
            e = self.session.by_id.get(int(iid[2:]))
            return [e] if e else []
        if iid.startswith("d|") and iid in self._folder_info:
            cat_key, rel_dir = self._folder_info[iid]
            return list(self._groups.get(cat_key, {}).get(rel_dir, []))
        if iid.startswith("c|"):
            cat_key = iid[2:]
            return [e for lst in self._groups.get(cat_key, {}).values() for e in lst]
        return []

    def selected_entries(self) -> list[PlanEntry]:
        seen: dict[int, PlanEntry] = {}
        for iid in self.tree.selection():
            for e in self.entries_for(iid):
                seen[e.id] = e
        return list(seen.values())

    def selected_file_entry(self) -> Optional[PlanEntry]:
        sel = self.tree.selection()
        if len(sel) == 1 and sel[0].startswith("e|"):
            entries = self.entries_for(sel[0])     # empty if the row went stale
            return entries[0] if entries else None
        return None

    def _toggle_entries(self, entries: list[PlanEntry]) -> None:
        if not entries:
            return
        value = not all(e.checked for e in entries)
        self.app.set_checked([e.id for e in entries], value)

    def _sort(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col, self._sort_desc = col, col in ("size", "date", "conf")
        arrow = " ▼" if self._sort_desc else " ▲"
        self.tree.heading("#0", text="Name" + (arrow if col == "#0" else ""))
        for key, title, *_ in COLUMNS:
            self.tree.heading(key, text=title + (arrow if col == key else ""))
        self.load(self.session, preserve=True)

    def expand_all(self, value: bool) -> None:
        for cat_key, iid in self._cat_nodes.items():
            self.tree.item(iid, open=value)
            if value:
                self._populate_category(cat_key)
        if value:
            # One folder per event-loop turn so the window stays responsive.
            folders = list(self._folder_info)
            session = self.session

            def chain(i: int = 0) -> None:
                if i >= len(folders) or self.session is not session:
                    return
                iid = folders[i]
                if self.tree.exists(iid):
                    self.tree.item(iid, open=True)
                    self._populate_folder(iid)
                self.after(1, chain, i + 1)
            chain()
        else:
            for iid in self._folder_info:
                self.tree.item(iid, open=False)

    # ------------------------------------------------------------------ #
    # events
    # ------------------------------------------------------------------ #
    def _on_open(self, _event=None) -> None:
        iid = self.tree.focus()
        if iid.startswith("c|"):
            self._populate_category(iid[2:])
        elif iid.startswith("d|"):
            self._populate_folder(iid)

    def _on_select(self, _event=None) -> None:
        self.app.on_tree_selection(self.selected_entries(), self.selected_file_entry(),
                                   list(self.tree.selection()))

    def _on_click(self, event) -> Optional[str]:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return None
        region = self.tree.identify("region", event.x, event.y)
        element = self.tree.identify_element(event.x, event.y)
        if region == "tree" and "image" in str(element):
            self._toggle_entries(self.entries_for(iid))
            return "break"
        return None

    def _on_double(self, event) -> Optional[str]:
        iid = self.tree.identify_row(event.y)
        if iid.startswith("e|"):
            entries = self.entries_for(iid)
            if entries:
                self.app.open_file(entries[0].item.path)
            return "break"
        return None

    def _on_space(self, _event=None) -> str:
        self._toggle_entries(self.selected_entries())
        return "break"

    def _on_delete(self, _event=None) -> str:
        entries = self.selected_entries()
        if entries:
            self.app.set_checked([e.id for e in entries], False)
        return "break"

    def _select_all(self, _event=None) -> str:
        self.tree.selection_set(list(self._cat_nodes.values()))
        return "break"

    def _on_menu_key(self, _event=None) -> str:
        sel = self.tree.selection()
        if sel:
            bbox = self.tree.bbox(sel[0])
            x = self.tree.winfo_rootx() + (bbox[0] + 40 if bbox else 40)
            y = self.tree.winfo_rooty() + (bbox[1] + bbox[3] if bbox else 40)
            self._popup(x, y)
        return "break"

    def _on_right_click(self, event) -> str:
        iid = self.tree.identify_row(event.y)
        if iid and iid not in self.tree.selection():
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        if self.tree.selection():
            self._popup(event.x_root, event.y_root)
        return "break"

    def _popup(self, x: int, y: int) -> None:
        entries = self.selected_entries()
        if not entries or self.session is None:
            return
        if self._menu is not None:
            self._menu.destroy()
        bg, fg = theme.pick(theme.SURFACE), theme.pick(theme.TEXT)
        active = "#DBEAFE" if not theme.is_dark() else "#1E3A8A"
        m = tk.Menu(self, tearoff=False, background=bg, foreground=fg, activebackground=active,
                    activeforeground=fg, font=(theme.FONT, 10), relief="flat", borderwidth=1)
        self._menu = m
        ids = [e.id for e in entries]
        n = len(entries)
        plural = f"{n:,} files" if n > 1 else "this file"
        m.add_command(label=f"Include {plural}", accelerator="Space",
                      command=lambda: self.app.set_checked(ids, True))
        m.add_command(label=f"Exclude {plural}", accelerator="Del",
                      command=lambda: self.app.set_checked(ids, False))
        photos = [e.id for e in entries
                  if e.item.ext in (config.IMAGE_EXT | config.RAW_EXT)]
        if photos:
            m.add_separator()
            m.add_command(label="Move to Notes & Documents",
                          command=lambda: self.app.override(photos, config.CAT_NOTES))
            m.add_command(label="Move to General photos",
                          command=lambda: self.app.override(photos, config.CAT_GENERAL))
            if any(self.session.by_id[i].overridden for i in photos):
                m.add_command(label="Reset to automatic category",
                              command=lambda: self.app.reset_override(photos))
        first = entries[0]
        exts = sorted({e.item.ext for e in entries if e.item.ext})
        rel_dirs = sorted({e.item.rel_dir for e in entries})
        m.add_separator()
        if len(exts) == 1:
            ext = exts[0]
            m.add_command(label=f"Exclude all .{ext} files",
                          command=lambda: self.app.exclude_extension(ext, remember=False))
            m.add_command(label=f"Always ignore .{ext} files (save to ignore list)",
                          command=lambda: self.app.exclude_extension(ext, remember=True))
        if len(rel_dirs) == 1:
            rd = rel_dirs[0]
            name = rd or "the top folder"
            m.add_command(label=f"Exclude folder “{name}”",
                          command=lambda: self.app.exclude_folder(rd, remember=False))
            if rd:
                m.add_command(label=f"Always ignore folder “{name}” (save to ignore list)",
                              command=lambda: self.app.exclude_folder(rd, remember=True))
        if n == 1:
            m.add_separator()
            m.add_command(label="Open file", command=lambda: self.app.open_file(first.item.path))
            m.add_command(label="Open file location",
                          command=lambda: self.app.reveal(first.item.path))
        m.add_separator()
        m.add_command(label="Expand all", command=lambda: self.expand_all(True))
        m.add_command(label="Collapse all", command=lambda: self.expand_all(False))
        try:
            m.tk_popup(x, y)
        finally:
            m.grab_release()
