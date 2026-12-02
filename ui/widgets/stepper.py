"""Five-step progress indicator: Select -> Scan -> Review -> Apply -> Done."""

from __future__ import annotations

import customtkinter as ctk

from ui import theme

STEPS = ("Select", "Scan", "Review", "Apply", "Done")


class Stepper(ctk.CTkFrame):
    def __init__(self, master, **kw) -> None:
        super().__init__(master, fg_color="transparent", **kw)
        self._dots: list[ctk.CTkLabel] = []
        self._labels: list[ctk.CTkLabel] = []
        self._current = 0
        for i, name in enumerate(STEPS):
            if i:
                ctk.CTkFrame(self, width=22, height=2, fg_color=theme.BORDER).pack(
                    side="left", padx=(10, 8))
            dot = ctk.CTkLabel(self, text=str(i + 1), width=24, height=24, corner_radius=12,
                               font=theme.font(12, "bold"))
            dot.pack(side="left")
            # Explicit width (measured in bold) so switching to bold never clips the text.
            width = theme.font(12, "bold").measure(name) + 6
            lbl = ctk.CTkLabel(self, text=name, font=theme.font(12), width=width, anchor="w")
            lbl.pack(side="left", padx=(4, 0))
            self._dots.append(dot)
            self._labels.append(lbl)
        self.set_step(0)

    @property
    def current(self) -> int:
        return self._current

    def set_step(self, index: int) -> None:
        self._current = max(0, min(len(STEPS) - 1, index))
        for i, (dot, lbl) in enumerate(zip(self._dots, self._labels)):
            if i < self._current:
                dot.configure(fg_color=theme.SUCCESS, text="✓", text_color="white")
                lbl.configure(text_color=theme.TEXT, font=theme.font(12))
            elif i == self._current:
                dot.configure(fg_color=theme.ACCENT, text=str(i + 1), text_color="white")
                lbl.configure(text_color=theme.TEXT, font=theme.font(12, "bold"))
            else:
                dot.configure(fg_color=theme.CHIP_OFF, text=str(i + 1),
                              text_color=theme.TEXT_MUTED)
                lbl.configure(text_color=theme.TEXT_MUTED, font=theme.font(12))
