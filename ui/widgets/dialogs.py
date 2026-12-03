"""Modal dialogs: generic message, apply confirmation, result summary,
modified-copy undo prompt and the extension include/exclude picker."""

from __future__ import annotations

import tkinter as tk
from typing import Any, Callable, Optional, Sequence

import customtkinter as ctk

from core.models import ExecutionResult, UndoResult
from core.session import Summary
from core.utils import format_size, resource_path
from ui import theme
from ui.widgets.keyboard import enable_keyboard

_TITLE_BAR = 40     # window title bar + border allowance, in unscaled units


def work_area(widget: tk.Misc) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) in real pixels of the usable area (taskbar excluded)
    of the monitor showing ``widget``; falls back to the whole primary screen."""
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        monitor = user32.MonitorFromWindow(widget.winfo_id(), 2)  # MONITOR_DEFAULTTONEAREST
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            r = info.rcWork
            if r.right - r.left > 200 and r.bottom - r.top > 200:
                return r.left, r.top, r.right, r.bottom
    except Exception:       # non-Windows, or the call failed: use the plain screen size
        pass
    try:
        return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight() - 48
    except tk.TclError:
        return 0, 0, 1366, 720


def point_on_a_monitor(x: int, y: int) -> bool:
    """True if the screen point (real pixels) lies on a connected monitor."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        return bool(user32.MonitorFromPoint(wintypes.POINT(x, y), 0))  # DEFAULTTONULL
    except Exception:       # not Windows: assume yes
        return True


class _ModalCount(type):
    """Counts a dialog as open on its owner from the moment it is *constructed*.

    CTkToplevel's constructor runs ``update()``, which processes pending clicks and
    shortcuts; counting only in ``show()`` would let one of them start a second
    action while the dialog is being built. A failed constructor releases the count.
    """

    def __call__(cls, master, *args, **kwargs):
        owner = master.winfo_toplevel()
        owner._modal_open = getattr(owner, "_modal_open", 0) + 1
        try:
            dlg = super().__call__(master, *args, **kwargs)
        except BaseException:
            owner._modal_open -= 1
            raise
        dlg._modal_owner = owner
        return dlg


class Dialog(ctk.CTkToplevel, metaclass=_ModalCount):
    """Centered, modal CTkToplevel. ``show()`` blocks (event loop keeps running)."""

    def _release_modal(self) -> None:
        owner = self.__dict__.pop("_modal_owner", None)
        if owner is not None:
            owner._modal_open -= 1

    def destroy(self) -> None:
        self._release_modal()
        super().destroy()

    def __init__(self, master: tk.Misc, title: str, width: int = 480, height: int = 260,
                 resizable: bool = False) -> None:
        super().__init__(master)
        self.withdraw()
        self.title(title)
        self.result: Any = None
        self.configure(fg_color=theme.BG)
        # transient() must come before CTk's resizable(): in the other order a dialog
        # destroyed before the event loop runs (e.g. its constructor failed) crashes
        # the whole process with an access violation inside Tk.
        self.transient(master.winfo_toplevel())
        self.resizable(resizable, resizable)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _e: self.cancel())
        self._size = (width, height)
        icon = resource_path("assets/icon.ico")
        if icon.exists():
            # CTkToplevel resets the icon ~200 ms after creation; set ours afterwards.
            self.after(250, lambda: self._safe(lambda: self.iconbitmap(str(icon))))

    def _safe(self, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except tk.TclError:
            pass

    # CTkToplevel schedules titlebar/icon callbacks 5-200 ms after creation. If the
    # dialog was closed quickly they would hit a destroyed window; ignore them.
    def _alive(self) -> bool:
        try:
            return bool(self.winfo_exists())
        except tk.TclError:
            return False

    def _revert_withdraw_after_windows_set_titlebar_color(self) -> None:
        if self._alive():
            super()._revert_withdraw_after_windows_set_titlebar_color()

    def _windows_set_titlebar_icon(self) -> None:
        if self._alive():
            super()._windows_set_titlebar_icon()

    def _windows_set_titlebar_color(self, color_mode: str) -> None:
        # scheduled 10 ms after creation (and on theme changes); it withdraws and
        # updates the window, so it must not run on a dialog that is already closed
        if self._alive():
            self._recolouring = True    # it calls update(): a close() in there must wait
            try:
                super()._windows_set_titlebar_color(color_mode)
            except tk.TclError:
                pass
            finally:
                self._recolouring = False

    def _set_scaled_min_max(self) -> None:
        # scheduled 1 s after resizable()/minsize(): a dialog answered with Enter
        # in under a second is already gone by then
        if self._alive():
            try:
                super()._set_scaled_min_max()
            except tk.TclError:
                pass

    def iconbitmap(self, *args, **kwargs):  # type: ignore[override]
        if not self._alive():
            return None
        try:
            return super().iconbitmap(*args, **kwargs)
        except tk.TclError:
            return None

    def minsize(self, width=None, height=None):  # type: ignore[override]
        # A minimum size larger than the screen (small laptop at 150-200 % scaling)
        # would push the buttons off-screen; never ask for more than fits.
        if width is not None and height is not None:
            scale = self._get_window_scaling() or 1.0
            left, top, right, bottom = work_area(self.master.winfo_toplevel())
            width = min(width, int((right - left - 16) / scale))
            height = min(height, int((bottom - top - _TITLE_BAR * scale) / scale))
        return super().minsize(width, height)

    def _place(self) -> None:
        """Size and centre the dialog over its owner, kept inside the work area.

        ``self._size`` is in CTk (unscaled) units, ``winfo_req*`` in real pixels;
        everything is computed in real pixels and converted back for ``geometry``.
        """
        self.update_idletasks()
        master = self.master.winfo_toplevel()
        scale = self._get_window_scaling() or 1.0
        w = max(round(self._size[0] * scale), self.winfo_reqwidth())
        h = max(round(self._size[1] * scale), self.winfo_reqheight())
        left, top, right, bottom = work_area(master)
        w = min(w, right - left - 16)
        h = min(h, bottom - top - round(_TITLE_BAR * scale))
        try:
            x = master.winfo_rootx() + (master.winfo_width() - w) // 2
            y = master.winfo_rooty() + (master.winfo_height() - h) // 3
        except tk.TclError:
            x, y = left + 100, top + 100
        x = max(left, min(x, right - w - 8))
        y = max(top, min(y, bottom - h - round(_TITLE_BAR * scale)))
        self.geometry(f"{max(1, round(w / scale))}x{max(1, round(h / scale))}+{x}+{y}")

    def show(self) -> Any:
        # The owner counts open modals (see _ModalCount): until the grab below takes
        # effect a second click or shortcut still reaches the main window, and its
        # actions check the count so they cannot start twice (e.g. two Apply runs).
        owner = self.master.winfo_toplevel()
        try:
            previous = self.grab_current()      # e.g. History, open when this appeared
        except tk.TclError:
            previous = None
        try:
            enable_keyboard(self)
            self._place()
            self.deiconify()
            self.lift()
            self._grab()
            self.wait_window()
        finally:
            self._release_modal()
            # Closing releases the grab; hand it back so the dialog underneath (the
            # owner, or whichever dialog held it) is modal again.
            for back in (owner, previous):
                if isinstance(back, Dialog) and back is not self and back._alive():
                    back._grab()
                    break
        return self.result

    def _grab(self) -> None:
        if not self._alive():
            return
        try:
            self.update_idletasks()
            self.grab_set()
            self.focus_force()
        except tk.TclError:          # not viewable yet: try again shortly
            self.after(20, self._grab)

    def close(self, result: Any = None) -> None:
        if getattr(self, "_recolouring", False):
            # Enter/Esc processed inside CTk's titlebar update(): destroying now would
            # pull the window out from under that code. Close right after it returns.
            self.after(15, lambda: self.close(result))
            return
        self.result = result
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def cancel(self) -> None:
        self.close(None)

    # helpers -------------------------------------------------------------
    def button_row(self, parent, buttons: Sequence[tuple[str, Any, str]]) -> ctk.CTkFrame:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        for label, value, style in reversed(buttons):
            if style == "primary":
                b = theme.primary_button(row, label, lambda v=value: self.close(v), width=120,
                                         height=34)
            elif style == "danger":
                b = ctk.CTkButton(row, text=label, command=lambda v=value: self.close(v),
                                  fg_color=theme.DANGER, hover_color=theme.DANGER_HOVER,
                                  width=120, height=34, corner_radius=theme.RADIUS,
                                  font=theme.font(13, "bold"))
            else:
                b = theme.neutral_button(row, label, lambda v=value: self.close(v), width=110,
                                         height=34)
            b.pack(side="right", padx=(theme.PAD, 0))
        return row


class MessageDialog(Dialog):
    ICONS = {"info": ("ℹ", theme.ACCENT), "warning": ("⚠", theme.AMBER),
             "error": ("✕", theme.DANGER), "success": ("✓", theme.SUCCESS),
             "question": ("?", theme.ACCENT)}

    def __init__(self, master, title: str, message: str, kind: str = "info",
                 buttons: Sequence[tuple[str, Any, str]] = (("OK", True, "primary"),),
                 detail: str = "", width: int = 500) -> None:
        super().__init__(master, title, width=width, height=10)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=(20, 0))
        # buttons outside the text grid, packed first: a clamped height never hides them
        self.button_row(self, buttons).pack(side="bottom", fill="x", padx=20, pady=20,
                                            before=body)
        glyph, color = self.ICONS.get(kind, self.ICONS["info"])
        ctk.CTkLabel(body, text=glyph, width=40, height=40, corner_radius=20, fg_color=color,
                     text_color="white", font=theme.font(20, "bold")).grid(
            row=0, column=0, rowspan=2, sticky="n", padx=(0, 14))
        ctk.CTkLabel(body, text=message, font=theme.font(14), justify="left", anchor="w",
                     wraplength=width - 120).grid(row=0, column=1, sticky="w")
        if detail:
            ctk.CTkLabel(body, text=detail, font=theme.font(12), justify="left", anchor="w",
                         text_color=theme.TEXT_MUTED, wraplength=width - 120).grid(
                row=1, column=1, sticky="w", pady=(8, 0))
        body.columnconfigure(1, weight=1)
        default = next((v for _l, v, s in buttons if s == "primary"), None)
        if default is not None:
            self.bind("<Return>", lambda _e: self.close(default))


def message(master, title: str, text: str, kind: str = "info", detail: str = "") -> None:
    MessageDialog(master, title, text, kind, detail=detail).show()


def ask(master, title: str, text: str, buttons: Sequence[tuple[str, Any, str]],
        kind: str = "question", detail: str = "") -> Any:
    return MessageDialog(master, title, text, kind, buttons, detail).show()


class ConfirmApplyDialog(Dialog):
    def __init__(self, master, summary: Summary, mode: str, dest: str,
                 warnings: list[str], source: str = "") -> None:
        super().__init__(master, "Confirm", width=540, height=10)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=20)
        verb = "Move" if mode == "move" else "Copy"
        heading = ctk.CTkLabel(body, text=f"{verb} {summary.selected:,} files?",
                               font=theme.font(20, "bold"), anchor="w")
        heading.pack(fill="x")
        rows = [("Files", f"{summary.selected:,}"),
                ("Total size", format_size(summary.selected_bytes))]
        if source:
            rows.append(("From", source))
        rows += [("Destination", dest),
                ("Renamed (name clashes)", f"{summary.conflicts:,}"),
                ("Excluded / left in place", f"{summary.excluded:,}")]
        if summary.duplicates:
            rows.append(("Duplicates skipped", f"{summary.duplicates:,}"))
        grid = ctk.CTkFrame(body, fg_color=theme.SURFACE, corner_radius=theme.RADIUS)
        grid.pack(fill="x", pady=(12, 0))
        grid.columnconfigure(1, weight=1)
        for i, (k, v) in enumerate(rows):
            ctk.CTkLabel(grid, text=k, font=theme.font(13), text_color=theme.TEXT_MUTED,
                         anchor="w").grid(row=i, column=0, sticky="w", padx=14, pady=3)
            ctk.CTkLabel(grid, text=v, font=theme.font(13, "bold"), anchor="w",
                         wraplength=320, justify="left").grid(row=i, column=1, sticky="w",
                                                              padx=(0, 14), pady=3)
        if mode == "move":
            warn = ("Move mode removes the files from the source folder. You can undo the "
                    "run afterwards from History.")
            self._banner(body, warn, theme.AMBER, "#111827")
        else:
            self._banner(body, "Copy mode leaves your original files untouched.",
                         theme.SUCCESS, "white")
        for w in warnings:
            self._banner(body, w, theme.DANGER, "white")
        style = "danger" if mode == "move" else "primary"
        self.button_row(body, [("Cancel", False, "neutral"),
                               (f"{verb} files", True, style)]).pack(
            fill="x", pady=(18, 0), side="bottom", before=heading)
        self.bind("<Return>", lambda _e: self.close(True))

    @staticmethod
    def _banner(parent, text: str, bg: str, fg: str) -> None:
        f = ctk.CTkFrame(parent, fg_color=bg, corner_radius=theme.RADIUS)
        f.pack(fill="x", pady=(10, 0))
        ctk.CTkLabel(f, text=text, text_color=fg, font=theme.font(12), wraplength=470,
                     justify="left", anchor="w").pack(fill="x", padx=12, pady=8)


class ResultDialog(Dialog):
    """Final success screen with Open destination / Undo buttons."""

    def __init__(self, master, result: ExecutionResult, mode: str) -> None:
        super().__init__(master, "Done", width=580, height=10, resizable=True)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=20)
        cancelled = result.status == "cancelled"
        ok = not result.errors and not cancelled
        verb = "moved" if mode == "move" else "copied"
        glyph, color = ("✓", theme.SUCCESS) if ok else ("!", theme.AMBER)
        head = ctk.CTkFrame(body, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(head, text=glyph, width=48, height=48, corner_radius=24, fg_color=color,
                     text_color="white", font=theme.font(24, "bold")).pack(side="left")
        title = (f"Cancelled after {result.done:,} files" if cancelled
                 else f"{result.done:,} files {verb}")
        sub = f"{format_size(result.bytes_done)} organised"
        if result.renamed_at_write:
            sub += f" · {result.renamed_at_write} renamed at write time"
        txt = ctk.CTkFrame(head, fg_color="transparent")
        txt.pack(side="left", padx=14)
        ctk.CTkLabel(txt, text=title, font=theme.font(20, "bold"), anchor="w").pack(fill="x")
        ctk.CTkLabel(txt, text=sub, font=theme.font(13), text_color=theme.TEXT_MUTED,
                     anchor="w").pack(fill="x")
        if result.errors:
            ctk.CTkLabel(body, text=f"{len(result.errors):,} files were skipped or failed:",
                         font=theme.font(13, "bold"), anchor="w").pack(fill="x", pady=(16, 4))
            box = ctk.CTkTextbox(body, height=180, font=theme.font(12), wrap="none")
            box.pack(fill="both", expand=True)
            for err in result.errors[:2000]:
                box.insert("end", f"{err.message}\n    {err.path}\n")
            if len(result.errors) > 2000:
                box.insert("end", f"… and {len(result.errors) - 2000:,} more (see app.log)\n")
            box.configure(state="disabled")
        ctk.CTkLabel(body, text="You can undo this run at any time from History.",
                     font=theme.font(12), text_color=theme.TEXT_MUTED, anchor="w").pack(
            fill="x", pady=(14, 0))
        self.button_row(body, [("Undo this run", "undo", "neutral"),
                               ("Close", "close", "neutral"),
                               ("Open destination", "open", "primary")]).pack(
            fill="x", pady=(14, 0), side="bottom", before=head)


class ModifiedCopiesDialog(Dialog):
    """Copies undo should not delete silently. ``items``: (path, reason) pairs, where
    the reason is e.g. "modified after the run" or "its original no longer exists"."""

    def __init__(self, master, items: list[tuple[str, str]]) -> None:
        super().__init__(master, "Some copies need your decision", width=640, height=10,
                         resizable=True)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=20)
        heading = ctk.CTkLabel(body, text=f"{len(items):,} copies may no longer be disposable.",
                               font=theme.font(16, "bold"), anchor="w")
        heading.pack(fill="x")
        ctk.CTkLabel(body, text="They were changed or replaced after the run, or their "
                                "original is gone, so deleting them could lose data. "
                                "Keeping them is recommended.",
                     font=theme.font(13), anchor="w", justify="left", wraplength=580,
                     text_color=theme.TEXT_MUTED).pack(fill="x")
        box = ctk.CTkTextbox(body, height=150, font=theme.font(12), wrap="none")
        box.pack(fill="both", expand=True, pady=(10, 0))
        box.insert("end", "\n".join(f"{path}   ({reason})" for path, reason in items[:1000]))
        box.configure(state="disabled")
        self.button_row(body, [("Cancel undo", None, "neutral"),
                               ("Delete anyway", "delete", "danger"),
                               ("Keep these files", "skip", "primary")]).pack(
            fill="x", pady=(14, 0), side="bottom", before=heading)


class ExtensionDialog(Dialog):
    """Include/exclude whole extensions. Result: (included: dict[ext, bool], remember)."""

    def __init__(self, master, counts: list[tuple[str, int, int]]) -> None:
        super().__init__(master, "Include or exclude file types", width=440, height=520,
                         resizable=True)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=16)
        heading = ctk.CTkLabel(body, text="Uncheck a type to exclude every file of that type.",
                               font=theme.font(13), anchor="w")
        heading.pack(fill="x")
        tools = ctk.CTkFrame(body, fg_color="transparent")
        tools.pack(fill="x", pady=(8, 4))
        theme.neutral_button(tools, "Check all", lambda: self._all(True), width=90,
                             height=28).pack(side="left")
        theme.neutral_button(tools, "Uncheck all", lambda: self._all(False), width=90,
                             height=28).pack(side="left", padx=6)
        scroll = ctk.CTkScrollableFrame(body, fg_color=theme.SURFACE,
                                        corner_radius=theme.RADIUS)
        scroll.pack(fill="both", expand=True)
        self.vars: dict[str, tk.BooleanVar] = {}
        # A partly selected type shows as ticked; once the user touches it (or uses
        # Check all) a tick means "every file of this type", which differs from now.
        self._partial = {ext for ext, total, checked in counts if 0 < checked < total}
        self._touched: set[str] = set()
        for ext, total, checked in counts:
            var = tk.BooleanVar(value=checked > 0)
            var.trace_add("write", lambda *_a, k=ext: self._touched.add(k))
            self.vars[ext] = var
            label = f".{ext}" if ext else "(no extension)"
            state = "" if checked in (0, total) else f"   ({checked:,} of {total:,} selected)"
            ctk.CTkCheckBox(scroll, text=f"{label}   ·   {total:,} files{state}", variable=var,
                            font=theme.font(13)).pack(fill="x", padx=10, pady=3)
        self.remember = tk.BooleanVar(value=False)
        # bottom-anchored and packed before the list, so a short screen never clips them
        remember = ctk.CTkCheckBox(body, text="Remember excluded types in the ignore list",
                                   variable=self.remember, font=theme.font(12))
        remember.pack(fill="x", pady=(10, 0), side="bottom", before=heading)
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=(12, 0), side="bottom", before=remember)
        theme.primary_button(row, "Apply", self._ok, width=110, height=34).pack(side="right")
        theme.neutral_button(row, "Cancel", self.cancel, width=100, height=34).pack(
            side="right", padx=8)
        self._initial = {k: v.get() for k, v in self.vars.items()}

    def _all(self, value: bool) -> None:
        for v in self.vars.values():
            v.set(value)

    def _ok(self) -> None:
        changed = {k: v.get() for k, v in self.vars.items()
                   if v.get() != self._initial[k]
                   or (k in self._touched and k in self._partial)}
        self.close((changed, self.remember.get()))


def show_undo_result(master, res: UndoResult) -> None:
    kind = "success" if res.failed == 0 else "warning"
    detail = "\n".join(res.messages[:12])
    if len(res.messages) > 12:
        detail += f"\n… and {len(res.messages) - 12} more (see app.log)"
    message(master, "Undo finished", f"Undo finished: {res.summary()}.", kind, detail)
