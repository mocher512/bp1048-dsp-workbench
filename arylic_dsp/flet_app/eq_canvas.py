"""Interactive PEQ frequency response canvas (Flet Canvas + 1:1 drag manipulation)."""

from __future__ import annotations

import math
from typing import Any, Callable

import flet as ft
import flet.canvas as cv

from . import theme as T

FS = 48000.0
F_MIN = 20.0
F_MAX = 20000.0
DB_MIN = -20.0
DB_MAX = 20.0
LOG_SPAN = math.log10(F_MAX / F_MIN)


def biquad_mag_db(flt: dict[str, Any], f: float, fs: float = FS) -> float:
    fc = max(10.0, min(fs / 2.0 - 10.0, float(flt.get("freq_hz", 1000))))
    q = max(0.05, float(flt.get("q", 0.707)))
    gain = float(flt.get("gain_db", 0.0))
    ftype = str(flt.get("type", "PK")).upper()

    w0 = 2.0 * math.pi * fc / fs
    cosw = math.cos(w0)
    sinw = math.sin(w0)
    a_amp = 10.0 ** (gain / 40.0)
    alpha = sinw / (2.0 * q)

    if ftype == "PK":
        b0, b1, b2 = 1.0 + alpha * a_amp, -2.0 * cosw, 1.0 - alpha * a_amp
        a0, a1, a2 = 1.0 + alpha / a_amp, -2.0 * cosw, 1.0 - alpha / a_amp
    elif ftype == "LS":
        sq = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cosw + sq)
        b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cosw)
        b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cosw - sq)
        a0 = (a_amp + 1.0) + (a_amp - 1.0) * cosw + sq
        a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cosw)
        a2 = (a_amp + 1.0) + (a_amp - 1.0) * cosw - sq
    elif ftype == "HS":
        sq = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cosw + sq)
        b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cosw)
        b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cosw - sq)
        a0 = (a_amp + 1.0) - (a_amp - 1.0) * cosw + sq
        a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cosw)
        a2 = (a_amp + 1.0) - (a_amp - 1.0) * cosw - sq
    elif ftype == "LP":
        b0, b1, b2 = (1.0 - cosw) / 2.0, 1.0 - cosw, (1.0 - cosw) / 2.0
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    elif ftype == "HP":
        b0, b1, b2 = (1.0 + cosw) / 2.0, -(1.0 + cosw), (1.0 + cosw) / 2.0
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    elif ftype == "BP":
        b0, b1, b2 = alpha, 0.0, -alpha
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    elif ftype == "NH":
        b0, b1, b2 = 1.0, -2.0 * cosw, 1.0
        a0, a1, a2 = 1.0 + alpha, -2.0 * cosw, 1.0 - alpha
    else:
        return 0.0

    w = 2.0 * math.pi * f / fs
    cw, sw = math.cos(w), math.sin(w)
    c2w, s2w = math.cos(2.0 * w), math.sin(2.0 * w)
    num_re = (b0 + b1 * cw + b2 * c2w) / a0
    num_im = -(b1 * sw + b2 * s2w) / a0
    den_re = (a0 + a1 * cw + a2 * c2w) / a0
    den_im = -(a1 * sw + a2 * s2w) / a0
    mag2 = (num_re * num_re + num_im * num_im) / max(1e-18, den_re * den_re + den_im * den_im)
    return 10.0 * math.log10(max(1e-12, mag2))


def eval_eq_state_at(state: dict[str, Any] | None, freq: float) -> float:
    if not state or not state.get("enabled", False):
        return 0.0
    total = float(state.get("pre_gain_db", 0.0))
    for flt in state.get("filters", []):
        if flt.get("enabled"):
            total += biquad_mag_db(flt, freq)
    return total


class PeqCanvasChart:
    """Flet Canvas PEQ chart with 1:1 draggable filter handles and Main+Channel overlays."""

    def __init__(
        self,
        width: float = 640,
        height: float = 340,
        on_filter_drag: Callable[[int, int, float], None] | None = None,
        on_filter_drag_end: Callable[[int], None] | None = None,
    ) -> None:
        self._w = float(width)
        self._h = float(height)
        self._pad_l, self._pad_r, self._pad_t, self._pad_b = 42.0, 18.0, 24.0, 32.0
        self._state: dict[str, Any] | None = None
        self._overlays: list[tuple[str, str, bool, list[dict[str, Any]]]] = []
        self._summary_only: bool = False
        self._drag_idx: int | None = None
        self._on_filter_drag = on_filter_drag
        self._on_filter_drag_end = on_filter_drag_end

        self.canvas = cv.Canvas(shapes=[], width=self._w, height=self._h)
        self.gesture = ft.GestureDetector(
            content=self.canvas,
            on_pan_start=self._handle_pan_start,
            on_pan_update=self._handle_pan_update,
            on_pan_end=self._handle_pan_end,
        )
        self.control = ft.Container(
            content=self.gesture,
            bgcolor="#0B0D13",
            border=ft.Border.all(1, T.BORDER_SUBTLE),
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            width=self._w,
            height=self._h,
        )

    def resize(self, width: float, height: float) -> None:
        self._w = max(280.0, float(width))
        self._h = max(210.0, float(height))
        self.canvas.width = self._w
        self.canvas.height = self._h
        self.control.width = self._w
        self.control.height = self._h
        self.redraw()

    def _x_of(self, freq: float) -> float:
        pw = max(10.0, self._w - self._pad_l - self._pad_r)
        return self._pad_l + (math.log10(max(F_MIN, min(F_MAX, freq)) / F_MIN) / LOG_SPAN) * pw

    def _y_of(self, db: float) -> float:
        ph = max(10.0, self._h - self._pad_t - self._pad_b)
        return self._pad_t + ((DB_MAX - max(DB_MIN, min(DB_MAX, db))) / (DB_MAX - DB_MIN)) * ph

    def _freq_of_x(self, x: float) -> int:
        pw = max(10.0, self._w - self._pad_l - self._pad_r)
        frac = max(0.0, min(1.0, (x - self._pad_l) / pw))
        return max(20, min(20000, int(round(F_MIN * ((F_MAX / F_MIN) ** frac)))))

    def _db_of_y(self, y: float) -> float:
        ph = max(10.0, self._h - self._pad_t - self._pad_b)
        frac = max(0.0, min(1.0, (y - self._pad_t) / ph))
        return round(DB_MAX - frac * (DB_MAX - DB_MIN), 2)

    @staticmethod
    def _event_xy(e: Any) -> tuple[float, float] | None:
        pos = getattr(e, "local_position", None)
        if pos is not None:
            return float(pos.x), float(pos.y)
        lx = getattr(e, "local_x", None)
        ly = getattr(e, "local_y", None)
        if lx is not None and ly is not None:
            return float(lx), float(ly)
        return None

    def _handle_pan_start(self, e: ft.DragStartEvent) -> None:
        if not self._state:
            return
        xy = self._event_xy(e)
        if xy is None:
            return
        ex, ey = xy
        pre = float(self._state.get("pre_gain_db", 0.0))
        best_idx: int | None = None
        best_dist = 26.0  # generous touch hit radius (Apple HIG)
        for idx, flt in enumerate(self._state.get("filters", [])):
            if not flt.get("enabled"):
                continue
            fx = self._x_of(float(flt.get("freq_hz", 1000)))
            fy = self._y_of(float(flt.get("gain_db", 0.0)) + pre)
            dist = math.hypot(ex - fx, ey - fy)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        self._drag_idx = best_idx

    def _handle_pan_update(self, e: ft.DragUpdateEvent) -> None:
        if self._drag_idx is None or not self._state:
            return
        xy = self._event_xy(e)
        if xy is None:
            return
        ex, ey = xy
        flt = self._state["filters"][self._drag_idx]
        pre = float(self._state.get("pre_gain_db", 0.0))
        new_freq = self._freq_of_x(ex)
        new_gain = max(-24.0, min(24.0, round(self._db_of_y(ey) - pre, 2)))
        flt["freq_hz"] = new_freq
        if flt.get("type") not in ("LP", "HP", "BP", "NH"):
            flt["gain_db"] = new_gain
        self.redraw()
        if self._on_filter_drag:
            self._on_filter_drag(self._drag_idx, new_freq, flt["gain_db"])

    def _handle_pan_end(self, e: ft.DragEndEvent) -> None:
        idx = self._drag_idx
        self._drag_idx = None
        if idx is not None and self._on_filter_drag_end:
            self._on_filter_drag_end(idx)

    def set_data(
        self,
        state: dict[str, Any] | None,
        overlays: list[tuple[str, str, bool, list[dict[str, Any]]]] | None = None,
        summary_only: bool = False,
    ) -> None:
        self._state = state
        self._overlays = overlays or []
        self._summary_only = bool(summary_only)
        self.redraw()

    def redraw(self) -> None:
        shapes: list[cv.Shape] = []
        grid_paint = ft.Paint(color="#23293A", stroke_width=1, style=ft.PaintingStyle.STROKE)
        zero_paint = ft.Paint(color="#525D78", stroke_width=1.4, style=ft.PaintingStyle.STROKE)
        lbl_style = ft.TextStyle(color="#CBD5E1", size=11, weight=ft.FontWeight.W_600)
        axis_style = ft.TextStyle(color="#94A3B8", size=10, weight=ft.FontWeight.W_600)

        # Horizontal dB grid
        for db in range(-20, 21, 5):
            y = self._y_of(db)
            shapes.append(
                cv.Line(
                    self._pad_l, y, self._w - self._pad_r, y,
                    paint=zero_paint if db == 0 else grid_paint,
                )
            )
            shapes.append(
                cv.Text(4, y - 7, f"+{db}" if db > 0 else str(db), style=axis_style)
            )

        # Vertical frequency grid + clear OX frequency labels
        ox_freqs = (20, 30, 50, 100, 200, 300, 500, 1000, 2000, 3000, 5000, 10000, 20000)
        for freq in ox_freqs:
            x = self._x_of(freq)
            shapes.append(cv.Line(x, self._pad_t, x, self._h - self._pad_b, paint=grid_paint))
            if self._w < 460 and freq in (30, 300, 3000):
                continue
            lbl = f"{freq // 1000}k" if freq >= 1000 else str(freq)
            x_off = -12 if freq >= 10000 else (-8 if freq >= 100 else -6)
            shapes.append(cv.Text(max(self._pad_l - 6, min(self._w - 28, x + x_off)), self._h - self._pad_b + 7, lbl, style=lbl_style))
        shapes.append(cv.Text(self._w - 22, self._h - self._pad_b + 7, "Hz", style=axis_style))

        if not self._state:
            self.canvas.shapes = shapes
            try:
                self.canvas.update()
            except Exception:
                pass
            return

        # High-resolution 512-point log-spaced curve (silky smooth even for sharp high-Q peaks!)
        steps = 512
        freqs = [F_MIN * ((F_MAX / F_MIN) ** (i / steps)) for i in range(steps + 1)]

        # Overlay curves — ALWAYS solid crisp lines in distinct colors (never dashed!)
        legend_x = self._pad_l + 6
        for label, color_hex, _dashed, states_to_sum in self._overlays:
            pts = [
                (self._x_of(f), self._y_of(sum(eval_eq_state_at(s, f) for s in states_to_sum)))
                for f in freqs
            ]
            elems = [cv.Path.MoveTo(pts[0][0], pts[0][1])] + [cv.Path.LineTo(x, y) for x, y in pts[1:]]
            shapes.append(
                cv.Path(
                    elements=elems,
                    paint=ft.Paint(color=color_hex, stroke_width=2.0, style=ft.PaintingStyle.STROKE),
                )
            )
            shapes.append(cv.Text(legend_x, 4, "━ " + label, style=ft.TextStyle(color=color_hex, size=11, weight=ft.FontWeight.W_600)))
            legend_x += len(label) * 6.8 + 26

        # Primary channel curve + draggable handles (hidden in clean L+R Result Summary view)
        if not self._summary_only:
            enabled = bool(self._state.get("enabled", False))
            pre = float(self._state.get("pre_gain_db", 0.0))
            curve_color = T.ACCENT_BLUE if enabled else T.TEXT_MUTED
            pts_main = [(self._x_of(f), self._y_of(eval_eq_state_at(self._state, f))) for f in freqs]
            elems = [cv.Path.MoveTo(pts_main[0][0], pts_main[0][1])] + [cv.Path.LineTo(x, y) for x, y in pts_main[1:]]
            shapes.append(
                cv.Path(
                    elements=elems,
                    paint=ft.Paint(color=curve_color, stroke_width=2.6, style=ft.PaintingStyle.STROKE),
                )
            )
            shapes.append(
                cv.Text(legend_x, 4, "━ Bieżący kanał (przeciągnij punkty)", style=ft.TextStyle(color=curve_color, size=11, weight=ft.FontWeight.W_600))
            )

            # Draggable filter handles
            for idx, flt in enumerate(self._state.get("filters", [])):
                if not flt.get("enabled"):
                    continue
                cx = self._x_of(float(flt.get("freq_hz", 1000)))
                cy = self._y_of(float(flt.get("gain_db", 0.0)) + pre)
                is_active = idx == self._drag_idx
                r = 7.0 if is_active else 5.0
                shapes.append(cv.Circle(cx, cy, r + 2, paint=ft.Paint(color="#330A84FF", style=ft.PaintingStyle.FILL)))
                shapes.append(cv.Circle(cx, cy, r, paint=ft.Paint(color=T.ACCENT_GREEN if not is_active else T.ACCENT_AMBER, style=ft.PaintingStyle.FILL)))

        self.canvas.shapes = shapes
        try:
            self.canvas.update()
        except Exception:
            pass
