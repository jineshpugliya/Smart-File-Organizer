"""Keyboard access for CustomTkinter controls.

CTk 5.2 buttons, checkboxes, switches, sliders, segmented buttons and option menus
are drawn on canvases that Tk's Tab traversal skips and that have no key bindings.
``enable_keyboard(root)`` walks a widget tree and, for every such control:

* puts its canvas in the Tab order (skipped while the control is disabled),
* shows a focus ring while it has keyboard focus,
* activates it with Space / Enter (Left / Right for sliders and segmented buttons).

Entries and the ttk tree are native Tk widgets and already take focus.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

import customtkinter as ctk

from ui import theme

_MARK = "_sfo_keyboard"


def enable_keyboard(root: tk.Misc) -> None:
    stack = [root]
    while stack:
        w = stack.pop()
        if getattr(w, _MARK, False):
            continue
        try:
            if isinstance(w, ctk.CTkSegmentedButton):
                _segmented(w)
                continue                      # its inner buttons act as one control
            if isinstance(w, ctk.CTkButton):
                _button(w)
            elif isinstance(w, (ctk.CTkCheckBox, ctk.CTkSwitch)):
                _toggle(w)
            elif isinstance(w, ctk.CTkSlider):
                _slider(w)
            elif isinstance(w, ctk.CTkOptionMenu):
                _option_menu(w)
            stack.extend(w.winfo_children())
        except (tk.TclError, AttributeError, ValueError):
            continue                          # never let accessibility break the UI


# --------------------------------------------------------------------------- #
def _enabled(w) -> bool:
    try:
        # CTkSegmentedButton has no cget("state"); every CTk control keeps _state.
        state = getattr(w, "_state", "normal")
        return str(state) != "disabled" and bool(w.winfo_viewable())
    except tk.TclError:
        return False


def _setup(w, keys: dict[str, Callable[[], None]],
           ring_on: Callable[[], None], ring_off: Callable[[], None]) -> None:
    setattr(w, _MARK, True)
    canvas = w._canvas  # noqa: SLF001 - CTk draws every control on this canvas
    canvas.configure(takefocus=lambda _path: 1 if _enabled(w) else 0)

    def run(action: Callable[[], None]) -> str:
        if _enabled(w):
            action()
        return "break"

    for seq, action in keys.items():
        canvas.bind(seq, lambda _e, a=action: run(a))
    canvas.bind("<FocusIn>", lambda _e: _safe(ring_on), add="+")
    canvas.bind("<FocusOut>", lambda _e: _safe(ring_off), add="+")


def _safe(fn: Callable[[], None]) -> None:
    try:
        fn()
    except (tk.TclError, ValueError):
        pass


def _button(w: ctk.CTkButton) -> None:
    bw, bc = w.cget("border_width"), w.cget("border_color")
    activate = {"<space>": w.invoke, "<Return>": w.invoke, "<KP_Enter>": w.invoke}
    _setup(w, activate,
           lambda: w.configure(border_width=2, border_color=theme.FOCUS_RING),
           lambda: w.configure(border_width=bw, border_color=bc))


def _toggle(w) -> None:
    # A ticked checkbox paints its border in the fill colour, so a border ring would
    # vanish; highlight the label and show the hover state of the box instead.
    tc = w.cget("text_color")

    def on() -> None:
        w.configure(text_color=theme.ACCENT)
        getattr(w, "_on_enter", lambda *_: None)()

    def off() -> None:
        w.configure(text_color=tc)
        getattr(w, "_on_leave", lambda *_: None)()

    _setup(w, {"<space>": w.toggle, "<Return>": w.toggle}, on, off)


def _slider(w: ctk.CTkSlider) -> None:
    lo, hi = w.cget("from_"), w.cget("to")
    steps = w.cget("number_of_steps") or 100

    def nudge(direction: int) -> None:
        pos = (w.get() - lo) / (hi - lo) if hi != lo else 0.0
        pos = min(1.0, max(0.0, pos + direction / steps))
        value = lo + (hi - lo) * pos
        w.set(value)
        cmd = getattr(w, "_command", None)
        if cmd is not None:
            cmd(w.get())

    bc = w.cget("button_color")
    _setup(w, {"<Right>": lambda: nudge(1), "<Left>": lambda: nudge(-1),
               "<Up>": lambda: nudge(1), "<Down>": lambda: nudge(-1)},
           lambda: w.configure(button_color=theme.FOCUS_RING),
           lambda: w.configure(button_color=bc))


def _segmented(w: ctk.CTkSegmentedButton) -> None:
    values = list(w.cget("values"))

    def step(direction: int) -> None:
        if not values:
            return
        cur = w.get()
        i = values.index(cur) if cur in values else -1
        new = values[(i + direction) % len(values)]
        w.set(new)
        cmd = getattr(w, "_command", None)
        if cmd is not None:
            cmd(new)

    fg = w.cget("fg_color")
    _setup(w, {"<Right>": lambda: step(1), "<Left>": lambda: step(-1),
               "<space>": lambda: step(1)},
           lambda: w.configure(fg_color=theme.FOCUS_RING),
           lambda: w.configure(fg_color=fg))


def _option_menu(w: ctk.CTkOptionMenu) -> None:
    bc = w.cget("button_color")
    opener = w._open_dropdown_menu  # noqa: SLF001
    _setup(w, {"<space>": opener, "<Return>": opener, "<Down>": opener},
           lambda: w.configure(button_color=theme.FOCUS_RING),
           lambda: w.configure(button_color=bc))
