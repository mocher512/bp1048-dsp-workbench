"""Before vs After Room Measurement comparison chart (Flet Canvas)."""

from __future__ import annotations

import math
from typing import Any

import flet as ft
import flet.canvas as cv
import numpy as np

from . import theme as T

F_MIN = 20.0
F_MAX = 20000.0
DB_MIN = -18.0
DB_MAX = 18.0
LOG_SPAN = math.log10(F_MAX / F_MIN)


class RoomMeasurementChart:
    """Renders Before (dashed) vs After (solid) measured room curves for L and R."""

    def __init__(self, width: float = 640, height: float = 240) -> None:
        self._w = float(width)
        self._h = float(height)
        self._pad_l, self._pad_r, self._pad_t, self._pad_b = 42.0, 18.0, 24.0, 32.0
        self._last_args: tuple[Any, ...] | None = None
        self.canvas = cv.Canvas(shapes=[], width=self._w, height=self._h)
        self.control = ft.Container(
            content=self.canvas,
            bgcolor="#0B0D13",
            border=ft.Border.all(1, T.BORDER_SUBTLE),
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            width=self._w,
            height=self._h,
        )

    def resize(self, width: float, height: float) -> None:
        self._w = max(260.0, float(width))
        self._h = max(180.0, float(height))
        self.canvas.width = self._w
        self.canvas.height = self._h
        self.control.width = self._w
        self.control.height = self._h
        if self._last_args is not None:
            self.render(*self._last_args)

    def _x_of(self, freq: float) -> float:
        pw = max(10.0, self._w - self._pad_l - self._pad_r)
        return self._pad_l + (math.log10(max(F_MIN, min(F_MAX, freq)) / F_MIN) / LOG_SPAN) * pw

    def _y_of(self, db: float) -> float:
        ph = max(10.0, self._h - self._pad_t - self._pad_b)
        return self._pad_t + ((DB_MAX - max(DB_MIN, min(DB_MAX, db))) / (DB_MAX - DB_MIN)) * ph

    def render(
        self,
        freqs: np.ndarray,
        before_l: np.ndarray | None = None,
        before_r: np.ndarray | None = None,
        after_l: np.ndarray | None = None,
        after_r: np.ndarray | None = None,
    ) -> None:
        self._last_args = (freqs, before_l, before_r, after_l, after_r)
        shapes: list[cv.Shape] = []
        grid_p = ft.Paint(color="#23293A", stroke_width=1, style=ft.PaintingStyle.STROKE)
        zero_p = ft.Paint(color="#525D78", stroke_width=1.4, style=ft.PaintingStyle.STROKE)
        lbl_s = ft.TextStyle(color="#CBD5E1", size=11, weight=ft.FontWeight.W_600)
        axis_s = ft.TextStyle(color="#94A3B8", size=10, weight=ft.FontWeight.W_600)

        for db in (-18, -12, -6, 0, 6, 12, 18):
            y = self._y_of(db)
            shapes.append(cv.Line(self._pad_l, y, self._w - self._pad_r, y, paint=zero_p if db == 0 else grid_p))
            shapes.append(cv.Text(4, y - 7, f"+{db}" if db > 0 else str(db), style=axis_s))

        ox_freqs = (20, 30, 50, 100, 200, 300, 500, 1000, 2000, 3000, 5000, 10000, 20000)
        for f in ox_freqs:
            x = self._x_of(f)
            shapes.append(cv.Line(x, self._pad_t, x, self._h - self._pad_b, paint=grid_p))
            if self._w < 460 and f in (30, 300, 3000):
                continue
            lbl = f"{f // 1000}k" if f >= 1000 else str(f)
            x_off = -12 if f >= 10000 else (-8 if f >= 100 else -6)
            shapes.append(cv.Text(max(self._pad_l - 6, min(self._w - 28, x + x_off)), self._h - self._pad_b + 7, lbl, style=lbl_s))
        shapes.append(cv.Text(self._w - 22, self._h - self._pad_b + 7, "Hz", style=axis_s))

        # Full resolution (no jagged downsampling) + solid lines in distinct contrasting colors!
        f_sub = freqs

        def add_curve(arr: np.ndarray | None, color: str, width_px: float, label: str, lx: float) -> float:
            if arr is None:
                return lx
            pts = [(self._x_of(float(f)), self._y_of(float(db))) for f, db in zip(f_sub, arr)]
            elems = [cv.Path.MoveTo(pts[0][0], pts[0][1])] + [cv.Path.LineTo(x, y) for x, y in pts[1:]]
            shapes.append(cv.Path(elements=elems, paint=ft.Paint(color=color, stroke_width=width_px, style=ft.PaintingStyle.STROKE)))
            shapes.append(cv.Text(lx, 4, "━ " + label, style=ft.TextStyle(color=color, size=11, weight=ft.FontWeight.W_600)))
            return lx + len(label) * 6.8 + 26

        lx = self._pad_l + 6
        lx = add_curve(before_l, "#F59E0B", 1.9, "Przed L", lx)
        lx = add_curve(before_r, "#C084FC", 1.9, "Przed R", lx)
        lx = add_curve(after_l, T.ACCENT_BLUE, 2.6, "Po L", lx)
        lx = add_curve(after_r, T.ACCENT_GREEN, 2.6, "Po R", lx)

        if before_l is None and before_r is None and after_l is None and after_r is None:
            shapes.append(cv.Text(self._pad_l + 20, self._h / 2 - 8, "Wykonaj pomiar L i R w miejscu odsłuchu, aby zobaczyć wykres.", style=ft.TextStyle(color=T.TEXT_MUTED, size=12)))

        self.canvas.shapes = shapes
        try:
            self.canvas.update()
        except Exception:
            pass
