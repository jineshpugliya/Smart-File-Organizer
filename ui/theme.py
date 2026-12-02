"""Colours, fonts, spacing, ttk styling and generated icons."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Optional

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from core import config

FONT = "Segoe UI"
PAD = 8            # 8 px spacing grid
RADIUS = 8

ACCENT = config.ACCENT_COLOR
ACCENT_HOVER = "#2563EB"
AMBER = config.LOW_CONFIDENCE_COLOR
DANGER = "#DC2626"
DANGER_HOVER = "#B91C1C"
SUCCESS = "#16A34A"

# (light, dark) pairs, usable directly as CustomTkinter colours.
BG = ("#F3F4F6", "#111827")
SURFACE = ("#FFFFFF", "#1F2937")
SURFACE_ALT = ("#F9FAFB", "#273244")
BORDER = ("#E5E7EB", "#374151")
TEXT = ("#111827", "#F3F4F6")
TEXT_MUTED = ("#6B7280", "#9CA3AF")
CHIP_OFF = ("#E5E7EB", "#374151")
NEUTRAL_BTN = ("#E5E7EB", "#374151")
NEUTRAL_BTN_HOVER = ("#D1D5DB", "#4B5563")


def is_dark() -> bool:
    return ctk.get_appearance_mode() == "Dark"


def pick(pair: tuple[str, str]) -> str:
    return pair[1] if is_dark() else pair[0]


_FONTS: dict[tuple[int, str], ctk.CTkFont] = {}


def font(size: int = 13, weight: str = "normal") -> ctk.CTkFont:
    """Shared font objects (creating fonts per widget leaks Tk objects into GC cycles)."""
    key = (size, weight)
    f = _FONTS.get(key)
    if f is None:
        f = _FONTS[key] = ctk.CTkFont(family=FONT, size=size, weight=weight)
    return f


def category_color(key: str) -> str:
    return config.CATEGORY_BY_KEY[key].color


def neutral_button(master, text: str, command=None, width: int = 100, **kw) -> ctk.CTkButton:
    return ctk.CTkButton(master, text=text, command=command, width=width,
                         fg_color=NEUTRAL_BTN, hover_color=NEUTRAL_BTN_HOVER,
                         text_color=TEXT, font=font(13), corner_radius=RADIUS, **kw)


FOCUS_RING = ("#0F172A", "#F8FAFC")        # keyboard focus outline
ACCENT_DISABLED = ("#BFD4FB", "#2A3B5C")
TEXT_ON_DISABLED = ("#F8FAFC", "#8B9BB4")


def primary_button(master, text: str, command=None, width: int = 100, **kw) -> ctk.CTkButton:
    return ctk.CTkButton(master, text=text, command=command, width=width,
                         fg_color=ACCENT, hover_color=ACCENT_HOVER, font=font(13, "bold"),
                         text_color_disabled=TEXT_ON_DISABLED, corner_radius=RADIUS, **kw)


def set_primary_enabled(button: ctk.CTkButton, enabled: bool, **kw) -> None:
    """Enable/disable a primary button; CTkButton keeps its fill when disabled, so the
    fill is muted explicitly to make the disabled state obvious."""
    button.configure(state="normal" if enabled else "disabled",
                     fg_color=ACCENT if enabled else ACCENT_DISABLED, **kw)


# --------------------------------------------------------------------------- #
# ttk.Treeview styling (ttk widgets do not follow CustomTkinter's theme)
# --------------------------------------------------------------------------- #

def style_treeview(root: tk.Misc, scaling: float) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    bg, fg = pick(SURFACE), pick(TEXT)
    head_bg, border = pick(SURFACE_ALT), pick(BORDER)
    sel = "#DBEAFE" if not is_dark() else "#1E3A8A"
    row_h = int(30 * scaling)
    style.configure("SFO.Treeview", background=bg, fieldbackground=bg, foreground=fg,
                    rowheight=row_h, font=(FONT, 10), borderwidth=0, relief="flat",
                    bordercolor=border, lightcolor=bg, darkcolor=bg)
    style.map("SFO.Treeview", background=[("selected", sel)],
              foreground=[("selected", fg)])
    style.configure("SFO.Treeview.Heading", background=head_bg, foreground=pick(TEXT_MUTED),
                    font=(FONT, 9, "bold"), relief="flat", borderwidth=0, padding=(6, 6),
                    bordercolor=border, lightcolor=head_bg, darkcolor=head_bg)
    style.map("SFO.Treeview.Heading", background=[("active", pick(BORDER))])
    style.layout("SFO.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    # Tk's default indicator is tiny on high-DPI screens; make it a little bigger.
    style.configure("SFO.Treeview", indent=int(18 * scaling))


# --------------------------------------------------------------------------- #
# Generated icons (anti-aliased by drawing at 4x and downsampling)
# --------------------------------------------------------------------------- #

class IconFactory:
    """Creates and caches PhotoImages for tree rows. Recreate on theme change."""

    def __init__(self, root: tk.Misc, scaling: float) -> None:
        self.root = root
        self.size = max(14, int(16 * scaling))
        self._cache: dict[tuple, ImageTk.PhotoImage] = {}
        self._retired: dict[tuple, ImageTk.PhotoImage] = {}

    def clear(self) -> None:
        # Keep the previous generation alive until rows have been re-imaged, so the
        # tree never references a deleted image.
        self._retired = self._cache
        self._cache = {}

    def row_icon(self, state: str, color: Optional[str] = None,
                 glyph: Optional[str] = None) -> ImageTk.PhotoImage:
        """Checkbox (on/off/mixed), optionally followed by a colour dot or folder glyph."""
        key = (state, color, glyph, is_dark())
        img = self._cache.get(key)
        if img is None:
            img = ImageTk.PhotoImage(self._draw(state, color, glyph), master=self.root)
            self._cache[key] = img
        return img

    def _draw(self, state: str, color: Optional[str], glyph: Optional[str]) -> Image.Image:
        s = self.size
        k = 4
        extra = s + 6 if (color or glyph) else 0
        w = s + extra + 4
        im = Image.new("RGBA", (w * k, s * k), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        box = [k * 1, k * 1, k * (s - 1), k * (s - 1)]
        border = "#9CA3AF" if not is_dark() else "#6B7280"
        if state == "off":
            d.rounded_rectangle(box, radius=k * 3, outline=border, width=k * 1 + 2,
                                fill=pick(SURFACE))
        else:
            d.rounded_rectangle(box, radius=k * 3, fill=ACCENT)
            if state == "on":
                pts = [(k * s * 0.26, k * s * 0.52), (k * s * 0.44, k * s * 0.70),
                       (k * s * 0.76, k * s * 0.32)]
                d.line(pts, fill="white", width=int(k * s * 0.13), joint="curve")
            else:
                y = k * s / 2
                d.line([(k * s * 0.28, y), (k * s * 0.72, y)], fill="white",
                       width=int(k * s * 0.14))
        if color:
            cx = k * (s + 6 + s / 2)
            r = k * s * 0.32
            d.ellipse([cx - r, k * s / 2 - r, cx + r, k * s / 2 + r], fill=color)
        elif glyph == "folder":
            x0 = k * (s + 6)
            c = "#F59E0B" if not is_dark() else "#FBBF24"
            d.rounded_rectangle([x0, k * s * 0.22, x0 + k * s * 0.45, k * s * 0.40],
                                radius=k * 2, fill=c)
            d.rounded_rectangle([x0, k * s * 0.32, x0 + k * s, k * s * 0.84],
                                radius=k * 2, fill=c)
        return im.resize((w, s), Image.Resampling.LANCZOS)


def placeholder_image(kind: str, ext: str, size: int = 320) -> Image.Image:
    """Large placeholder for files without a thumbnail (videos, documents...)."""
    dark = is_dark()
    bg = (39, 50, 68) if dark else (243, 244, 246)
    fg = (156, 163, 175) if dark else (107, 114, 128)
    im = Image.new("RGB", (size, int(size * 0.75)), bg)
    d = ImageDraw.Draw(im)
    w, h = im.size
    color = {"video": "#8B5CF6", "document": "#3B82F6", "audio": "#EC4899"}.get(kind, None)
    accent = color or "#64748B"
    if kind == "video":
        d.rounded_rectangle([w * .3, h * .3, w * .7, h * .7], radius=12, fill=accent)
        d.polygon([(w * .46, h * .4), (w * .46, h * .6), (w * .58, h * .5)], fill="white")
    else:
        d.rounded_rectangle([w * .38, h * .2, w * .62, h * .72], radius=8, fill=accent)
        d.polygon([(w * .54, h * .2), (w * .62, h * .2), (w * .62, h * .3)], fill=bg)
        for i in range(3):
            y = h * (.38 + i * .09)
            d.line([(w * .43, y), (w * .57, y)], fill="white", width=3)
    try:
        from PIL import ImageFont
        f = ImageFont.truetype("segoeuib.ttf", 18)
    except OSError:
        f = None
    label = f".{ext.upper()}" if ext else "FILE"
    tw = d.textlength(label, font=f)
    d.text(((w - tw) / 2, h * .78), label, fill=fg, font=f)
    return im
