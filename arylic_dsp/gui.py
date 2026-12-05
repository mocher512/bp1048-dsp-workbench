"""Native PySide6 desktop GUI for Arylic DSP Workbench (Windows & Linux)."""

from __future__ import annotations

import copy
import json
import math
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QPointF, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import apo
from . import optimizer as eq_opt
from . import presets as preset_mgr
from . import protocol as proto
from .hid_transport import ArylicDspDevice

DARK_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #0f1117;
    color: #e6ebf5;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}
QTabWidget::pane {
    border: 1px solid #2b3345;
    border-radius: 8px;
    background: #131720;
}
QTabBar::tab {
    background: #171b24;
    color: #93a0b8;
    padding: 9px 18px;
    border: 1px solid #2b3345;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 4px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background: #1f2636;
    color: #ffffff;
    border-bottom: 2px solid #3b82f6;
}
QGroupBox {
    background: #171b24;
    border: 1px solid #2b3345;
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #93c5fd;
}
QPushButton {
    background-color: #1f2533;
    color: #e6ebf5;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 600;
}
QPushButton:hover { background-color: #2a3347; }
QPushButton:disabled { color: #64748b; background-color: #151922; }
QPushButton[variant="primary"] {
    background-color: #3b82f6;
    border-color: #3b82f6;
    color: #ffffff;
}
QPushButton[variant="primary"]:hover { background-color: #2563eb; }
QPushButton[variant="success"] {
    background-color: #10b981;
    border-color: #10b981;
    color: #ffffff;
}
QPushButton[variant="success"]:hover { background-color: #059669; }
QPushButton[variant="warning"] {
    background-color: #f59e0b;
    border-color: #f59e0b;
    color: #111827;
}
QPushButton[variant="warning"]:hover { background-color: #d97706; }
QPushButton[tile="true"] {
    text-align: left;
    padding: 12px 14px;
    background-color: #1a202e;
    border: 2px solid #2b3345;
    border-radius: 8px;
}
QPushButton[tile="true"]:hover { border-color: #3b82f6; }
QPushButton[tile="true"][active="true"] {
    border-color: #10b981;
    background-color: #112a24;
}
QPushButton[pill="true"] {
    border-radius: 14px;
    padding: 5px 14px;
}
QPushButton[pill="true"]:checked {
    background-color: #3b82f6;
    border-color: #3b82f6;
    color: #ffffff;
}
QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background-color: #1f2533;
    color: #e6ebf5;
    border: 1px solid #334155;
    border-radius: 5px;
    padding: 4px 6px;
}
QTableWidget {
    background-color: #131720;
    alternate-background-color: #171c28;
    gridline-color: #232a3b;
    border: 1px solid #2b3345;
    border-radius: 6px;
}
QHeaderView::section {
    background-color: #1a202e;
    color: #93a0b8;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #2b3345;
    font-weight: 600;
}
QScrollArea { border: none; background: transparent; }
QStatusBar { background: #171b24; border-top: 1px solid #2b3345; color: #93a0b8; }
"""

FILTER_TYPE_ITEMS = [
    ("PK", "PK (Peaking)"),
    ("LS", "LS (Low Shelf)"),
    ("HS", "HS (High Shelf)"),
    ("LP", "LP (Low Pass)"),
    ("HP", "HP (High Pass)"),
    ("BP", "BP (Band Pass)"),
    ("NH", "NH (Notch)"),
]


def _biquad_mag_db(flt: dict[str, Any], f: float, fs: float = 48000.0) -> float:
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


class PlusMinusSpin(QWidget):
    """Compact numeric control: [ + ] [ spinbox (scroll enabled) ] [ - ]."""

    def __init__(
        self,
        *,
        is_float: bool = True,
        minimum: float = -30.0,
        maximum: float = 12.0,
        step: float = 0.1,
        decimals: int = 1,
        suffix: str = "",
        spin_width: int = 72,
        btn_size: int = 24,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        self.spin: QDoubleSpinBox | QSpinBox
        if is_float:
            sp = QDoubleSpinBox()
            sp.setDecimals(decimals)
            sp.setRange(float(minimum), float(maximum))
            sp.setSingleStep(float(step))
            self.spin = sp
        else:
            sp_i = QSpinBox()
            sp_i.setRange(int(minimum), int(maximum))
            sp_i.setSingleStep(int(step))
            self.spin = sp_i

        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if suffix:
            self.spin.setSuffix(suffix)
        self.spin.setFixedWidth(spin_width)

        self.btn_plus = QPushButton("+")
        self.btn_plus.setFixedSize(btn_size, btn_size)
        self.btn_plus.setStyleSheet("padding: 0; font-size: 14px; font-weight: 700;")
        self.btn_plus.clicked.connect(self.spin.stepUp)

        self.btn_minus = QPushButton("-")
        self.btn_minus.setFixedSize(btn_size, btn_size)
        self.btn_minus.setStyleSheet("padding: 0; font-size: 15px; font-weight: 700;")
        self.btn_minus.clicked.connect(self.spin.stepDown)

        lay.addWidget(self.btn_plus)
        lay.addWidget(self.spin)
        lay.addWidget(self.btn_minus)

        self.valueChanged = self.spin.valueChanged

    def value(self) -> Any:
        return self.spin.value()

    def setValue(self, val: Any) -> None:
        self.spin.setValue(val)

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self.spin.setEnabled(enabled)
        self.btn_plus.setEnabled(enabled)
        self.btn_minus.setEnabled(enabled)


class EqChartWidget(QWidget):
    """Native Qt frequency response chart (20 Hz - 20 kHz, -20 dB .. +20 dB) with optional Main+Ch sum overlays."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(340)
        self._state: dict[str, Any] | None = None
        self._overlays: list[tuple[str, str, bool, list[dict[str, Any]]]] = []

    def set_eq_state(
        self,
        state: dict[str, Any] | None,
        overlays: list[tuple[str, str, bool, list[dict[str, Any]]]] | None = None,
    ) -> None:
        self._state = state
        self._overlays = overlays or []
        self.update()

    def _eval_state_at(self, st: dict[str, Any], freq: float) -> float:
        if not st or not st.get("enabled", False):
            return 0.0
        total = float(st.get("pre_gain_db", 0.0))
        for flt in st.get("filters", []):
            if flt.get("enabled"):
                total += _biquad_mag_db(flt, freq)
        return total

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#0b0e14"))
        p.setPen(QPen(QColor("#2b3345"), 1))
        p.drawRoundedRect(0, 0, w - 1, h - 1, 6, 6)

        pad_l, pad_r, pad_t, pad_b = 42, 14, 24, 24
        pw = max(10, w - pad_l - pad_r)
        ph = max(10, h - pad_t - pad_b)

        f_min, f_max = 20.0, 20000.0
        db_min, db_max = -20.0, 20.0
        log_span = math.log10(f_max / f_min)

        def x_of(freq: float) -> float:
            return pad_l + (math.log10(max(f_min, min(f_max, freq)) / f_min) / log_span) * pw

        def y_of(db: float) -> float:
            return pad_t + ((db_max - max(db_min, min(db_max, db))) / (db_max - db_min)) * ph

        p.setFont(QFont("Segoe UI", 8))

        # Horizontal dB grid
        for db in range(-20, 21, 5):
            y = y_of(db)
            col = QColor(148, 163, 184, 110) if db == 0 else QColor(148, 163, 184, 30)
            p.setPen(QPen(col, 1.2 if db == 0 else 1.0))
            p.drawLine(QPointF(pad_l, y), QPointF(w - pad_r, y))
            p.setPen(QColor("#8b98b0"))
            label = f"+{db}" if db > 0 else str(db)
            p.drawText(5, int(y + 4), label)

        # Vertical frequency grid
        for freq in (20, 30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            x = x_of(freq)
            p.setPen(QPen(QColor(148, 163, 184, 30), 1))
            p.drawLine(QPointF(x, pad_t), QPointF(x, h - pad_b))
            p.setPen(QColor("#8b98b0"))
            lbl = f"{freq // 1000}k" if freq >= 1000 else str(freq)
            p.drawText(int(x - 10), h - 6, lbl)

        if not self._state:
            return

        steps = 240
        freqs_arr = [f_min * ((f_max / f_min) ** (i / steps)) for i in range(steps + 1)]

        # Draw overlay curves (e.g. Main EQ alone, Main + Channel sum)
        legend_x = pad_l + 6
        for label, color_hex, dashed, states_to_sum in self._overlays:
            opath = QPainterPath()
            for i, freq in enumerate(freqs_arr):
                val = sum(self._eval_state_at(s, freq) for s in states_to_sum)
                pt = QPointF(x_of(freq), y_of(val))
                if i == 0:
                    opath.moveTo(pt)
                else:
                    opath.lineTo(pt)
            pen = QPen(QColor(color_hex), 2.0 if not dashed else 1.7)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawPath(opath)

            # Legend item
            p.setPen(QColor(color_hex))
            sym = "┄ " if dashed else "━ "
            txt = sym + label
            p.drawText(legend_x, 15, txt)
            legend_x += len(txt) * 7 + 12

        # Draw primary active channel curve
        enabled = bool(self._state.get("enabled", False))
        pre_gain = float(self._state.get("pre_gain_db", 0.0))
        active_filters = [f for f in self._state.get("filters", []) if f.get("enabled")]

        path = QPainterPath()
        for i, freq in enumerate(freqs_arr):
            total = self._eval_state_at(self._state, freq)
            pt = QPointF(x_of(freq), y_of(total))
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)

        curve_col = QColor("#3b82f6") if enabled else QColor("#64748b")
        p.setPen(QPen(curve_col, 2.3))
        p.drawPath(path)

        p.setPen(curve_col)
        p.drawText(legend_x, 15, "━ Bieżący kanał")

        # Active filter dots
        p.setBrush(QColor("#10b981"))
        p.setPen(Qt.PenStyle.NoPen)
        for flt in active_filters:
            cx = x_of(float(flt.get("freq_hz", 1000)))
            cy = y_of(float(flt.get("gain_db", 0.0)) + pre_gain)
            p.drawEllipse(QPointF(cx, cy), 4.0, 4.0)


class AddFilterFitDialog(QDialog):
    """Add an extra filter; if all 10 bands are full, re-optimize to fit into 10 bands."""

    def __init__(self, active_count: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Dodaj filtr do bieżącego kanału EQ")
        self.resize(390, 230)
        lay = QVBoxLayout(self)

        if active_count >= 10:
            msg = QLabel(
                "Wszystkie 10 pasm jest zajętych — nowy filtr zostanie dodany do krzywej "
                "i matematycznie upchnięty w limicie 10 pasm DSP."
            )
            msg.setStyleSheet("color: #f59e0b;")
        else:
            msg = QLabel(f"Masz {active_count}/10 aktywnych pasm — nowy filtr zostanie dodany w wolny slot.")
            msg.setStyleSheet("color: #93a0b8;")
        msg.setWordWrap(True)
        lay.addWidget(msg)

        grid = QGridLayout()
        grid.addWidget(QLabel("Typ filtra:"), 0, 0)
        self.combo_type = QComboBox()
        for code, text in FILTER_TYPE_ITEMS:
            self.combo_type.addItem(text, code)
        grid.addWidget(self.combo_type, 0, 1)

        grid.addWidget(QLabel("Częstotliwość:"), 1, 0)
        self.spin_freq = PlusMinusSpin(is_float=False, minimum=10, maximum=24000, step=1, suffix=" Hz", spin_width=82)
        self.spin_freq.setValue(1000)
        grid.addWidget(self.spin_freq, 1, 1)

        grid.addWidget(QLabel("Q:"), 2, 0)
        self.spin_q = PlusMinusSpin(is_float=True, minimum=0.05, maximum=30.0, step=0.001, decimals=3, spin_width=82)
        self.spin_q.setValue(1.414)
        grid.addWidget(self.spin_q, 2, 1)

        grid.addWidget(QLabel("Gain:"), 3, 0)
        self.spin_gain = PlusMinusSpin(is_float=True, minimum=-24.0, maximum=24.0, step=0.01, decimals=2, suffix=" dB", spin_width=82)
        self.spin_gain.setValue(-3.0)
        grid.addWidget(self.spin_gain, 3, 1)

        lay.addLayout(grid)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_ok = QPushButton("Dodaj i przelicz" if active_count >= 10 else "Dodaj filtr")
        btn_ok.setProperty("variant", "success")
        btn_ok.clicked.connect(self.accept)
        btns.addWidget(btn_ok)

        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)
        lay.addLayout(btns)

    def get_filter(self) -> proto.EqFilter:
        return proto.EqFilter(
            enabled=True,
            filter_type=str(self.combo_type.currentData()),
            freq_hz=int(self.spin_freq.value()),
            q=float(self.spin_q.value()),
            gain_db=float(self.spin_gain.value()),
        )


class ApoImportDialog(QDialog):
    """Dialog for loading and previewing Equalizer APO (.txt) filter files."""

    def __init__(self, eq_blocks: list[dict[str, Any]], selected_eq_id: int | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import filtrów Equalizer APO (.txt)")
        self.resize(640, 480)
        self.parsed_result: dict[str, Any] | None = None
        self.selected_target: str = "AUTO"

        layout = QVBoxLayout(self)

        info = QLabel(
            "Wczytaj plik z REW, AutoEQ lub Equalizer APO. Obsługuje Preamp, Channel: L / R oraz filtry PK, LS/LSC, HS/HSC, LP, HP, BP, NO."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #93a0b8;")
        layout.addWidget(info)

        top_row = QHBoxLayout()
        btn_file = QPushButton("Wybierz plik .txt...")
        btn_file.clicked.connect(self._pick_file)
        top_row.addWidget(btn_file)
        top_row.addStretch()
        layout.addLayout(top_row)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText(
            "Preamp: -3.5 dB\nFilter 1: ON PK Fc 65 Hz Gain -6.2 dB Q 4.2\nFilter 2: ON LSC Fc 105 Hz Gain +2.0 dB Q 0.71"
        )
        layout.addWidget(self.text_edit)

        self.preview_label = QLabel("Kliknij 'Podgląd', aby zweryfikować filtry przed wgraniem.")
        self.preview_label.setWordWrap(True)
        self.preview_label.setStyleSheet("background: #1a202e; padding: 8px; border-radius: 6px; color: #cbd5e1;")
        layout.addWidget(self.preview_label)

        bot_row = QHBoxLayout()
        self.target_combo = QComboBox()
        self.target_combo.addItem("Automatycznie (Channel: L/R lub wybrany kanał)", "AUTO")
        for b in eq_blocks:
            self.target_combo.addItem(f"Wgraj do: {b['name']}", str(b["effect_id"]))
        bot_row.addWidget(self.target_combo, 1)

        btn_parse = QPushButton("Podgląd")
        btn_parse.clicked.connect(self._parse_now)
        bot_row.addWidget(btn_parse)

        self.btn_apply = QPushButton("Wgraj do DSP (RAM)")
        self.btn_apply.setProperty("variant", "success")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._accept_import)
        bot_row.addWidget(self.btn_apply)

        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        bot_row.addWidget(btn_cancel)
        layout.addLayout(bot_row)

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wybierz plik Equalizer APO", "", "Pliki APO (*.txt *.cfg *.eq);;Wszystkie (*.*)")
        if not path:
            return
        self.text_edit.setPlainText(Path(path).read_text(encoding="utf-8", errors="replace"))
        self._parse_now()

    def _parse_now(self) -> None:
        txt = self.text_edit.toPlainText().strip()
        if not txt:
            return
        res = apo.parse_apo_text(txt)
        self.parsed_result = res
        lines: list[str] = []
        for ch, ch_info in res["channels"].items():
            lines.append(f"• Kanał {ch}: {ch_info['filter_count']} filtrów, Preamp {ch_info['preamp_db']:+.2f} dB")
            for w in ch_info.get("warnings", []):
                lines.append(f"  ⚠ {w}")
        for w in res.get("warnings", []):
            lines.append(f"⚠ {w}")
        self.preview_label.setText("\n".join(lines))
        self.btn_apply.setEnabled(True)

    def _accept_import(self) -> None:
        self.selected_target = str(self.target_combo.currentData())
        self.accept()


class ComparisonChartWidget(QWidget):
    """Comparison chart: APO Target (dashed) vs Fitted Main+Left / Main+Right (solid)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self._res: eq_opt.SplitOptimizationResult | None = None

    def set_result(self, res: eq_opt.SplitOptimizationResult | None) -> None:
        self._res = res
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#0b0e14"))
        p.setPen(QPen(QColor("#2b3345"), 1))
        p.drawRoundedRect(0, 0, w - 1, h - 1, 6, 6)

        pad_l, pad_r, pad_t, pad_b = 42, 14, 18, 24
        pw = max(10, w - pad_l - pad_r)
        ph = max(10, h - pad_t - pad_b)
        f_min, f_max = 20.0, 20000.0
        db_min, db_max = -20.0, 20.0
        log_span = math.log10(f_max / f_min)

        def x_of(freq: float) -> float:
            return pad_l + (math.log10(max(f_min, min(f_max, freq)) / f_min) / log_span) * pw

        def y_of(db: float) -> float:
            return pad_t + ((db_max - max(db_min, min(db_max, db))) / (db_max - db_min)) * ph

        p.setFont(QFont("Segoe UI", 8))
        for db in range(-20, 21, 5):
            y = y_of(db)
            col = QColor(148, 163, 184, 100) if db == 0 else QColor(148, 163, 184, 28)
            p.setPen(QPen(col, 1.1 if db == 0 else 1.0))
            p.drawLine(QPointF(pad_l, y), QPointF(w - pad_r, y))
            p.setPen(QColor("#8b98b0"))
            p.drawText(5, int(y + 4), f"+{db}" if db > 0 else str(db))

        for freq in (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            x = x_of(freq)
            p.setPen(QPen(QColor(148, 163, 184, 28), 1))
            p.drawLine(QPointF(x, pad_t), QPointF(x, h - pad_b))
            p.setPen(QColor("#8b98b0"))
            p.drawText(int(x - 10), h - 6, f"{freq // 1000}k" if freq >= 1000 else str(freq))

        if not self._res:
            p.setPen(QColor("#64748b"))
            p.drawText(pad_l + 20, h // 2, "Wczytaj pliki APO (L i R) i kliknij 'Przelicz optymalizację'.")
            return

        def draw_curve(vals: list[float], color: str, width: float, dashed: bool = False) -> None:
            path = QPainterPath()
            for i, (f, db) in enumerate(zip(self._res.freqs, vals)):
                pt = QPointF(x_of(f), y_of(db))
                if i == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            pen = QPen(QColor(color), width)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawPath(path)

        draw_curve(self._res.main_curve, "#94a3b8", 1.2, dashed=True)
        draw_curve(self._res.target_l, "#93c5fd", 1.6, dashed=True)
        draw_curve(self._res.target_r, "#fca5a5", 1.6, dashed=True)
        draw_curve(self._res.fit_l, "#3b82f6", 2.2, dashed=False)
        draw_curve(self._res.fit_r, "#ef4444", 2.2, dashed=False)

        # Legend
        p.setFont(QFont("Segoe UI", 8))
        p.setPen(QColor("#3b82f6")); p.drawText(pad_l + 8, 13, "━ Lewy (Main+L)")
        p.setPen(QColor("#93c5fd")); p.drawText(pad_l + 115, 13, "┄ Cel L")
        p.setPen(QColor("#ef4444")); p.drawText(pad_l + 180, 13, "━ Prawy (Main+R)")
        p.setPen(QColor("#fca5a5")); p.drawText(pad_l + 295, 13, "┄ Cel R")
        p.setPen(QColor("#94a3b8")); p.drawText(pad_l + 360, 13, "┄ Main EQ (wspólny)")


class SmartSplitApoDialog(QDialog):
    """Split >10 L/R Equalizer APO filters optimally across Main EQ + Left EQ + Right EQ."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Optymalizator APO: Rozłóż >10 filtrów na Main + Left + Right (do 20 pasm/kanał)")
        self.resize(820, 680)
        self.opt_result: eq_opt.SplitOptimizationResult | None = None
        self.apply_pregain: bool = True

        lay = QVBoxLayout(self)

        desc = QLabel(
            "Wczytaj jeden wspólny plik APO (z sekcjami Channel: L i Channel: R) albo dwa osobne pliki (Lewy i Prawy). "
            "Algorytm wydzieli część wspólną do Main EQ (do 10 pasm) i dopasuje różnice w Left/Right EQ (po 10 pasm)."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #93a0b8;")
        lay.addWidget(desc)

        btn_row = QHBoxLayout()
        btn_one = QPushButton("Wczytaj 1 plik L+R (.txt)")
        btn_one.setProperty("variant", "primary")
        btn_one.clicked.connect(self._load_combined_file)
        btn_row.addWidget(btn_one)

        btn_l = QPushButton("Wczytaj plik LEWY (.txt)")
        btn_l.clicked.connect(lambda: self._load_single_file(self.txt_left))
        btn_row.addWidget(btn_l)

        btn_r = QPushButton("Wczytaj plik PRAWY (.txt)")
        btn_r.clicked.connect(lambda: self._load_single_file(self.txt_right))
        btn_row.addWidget(btn_r)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        edits_row = QHBoxLayout()
        col_l = QVBoxLayout()
        col_l.addWidget(QLabel("Filtry APO — Kanał LEWY:"))
        self.txt_left = QPlainTextEdit()
        self.txt_left.setPlaceholderText("Wklej lub wczytaj filtry dla lewego kanału (np. 15–30 filtrów z REW)...")
        col_l.addWidget(self.txt_left)

        col_r = QVBoxLayout()
        col_r.addWidget(QLabel("Filtry APO — Kanał PRAWY:"))
        self.txt_right = QPlainTextEdit()
        self.txt_right.setPlaceholderText("Wklej lub wczytaj filtry dla prawego kanału (np. 15–30 filtrów z REW)...")
        col_r.addWidget(self.txt_right)

        edits_row.addLayout(col_l, 1)
        edits_row.addLayout(col_r, 1)
        lay.addLayout(edits_row, 1)

        opts_row = QHBoxLayout()
        opts_row.addWidget(QLabel("Maks. pasm w Main EQ:"))
        self.spin_main_bands = QSpinBox()
        self.spin_main_bands.setRange(1, 10)
        self.spin_main_bands.setValue(10)
        opts_row.addWidget(self.spin_main_bands)

        opts_row.addSpacing(12)
        opts_row.addWidget(QLabel("Dolny limit Main EQ (Hz):"))
        self.spin_main_min_hz = QSpinBox()
        self.spin_main_min_hz.setRange(20, 500)
        self.spin_main_min_hz.setValue(20)
        self.spin_main_min_hz.setToolTip("Ustaw np. 100 Hz jeśli używasz wyjścia subwoofera (Mono Channel EQ), aby Main EQ nie wpływał na sub.")
        opts_row.addWidget(self.spin_main_min_hz)

        opts_row.addSpacing(12)
        self.chk_auto_pregain = QCheckBox("Ustaw Pre Gain + kompensujący Post Gain (stała głośność)")
        self.chk_auto_pregain.setChecked(True)
        opts_row.addWidget(self.chk_auto_pregain)
        opts_row.addStretch()

        btn_calc = QPushButton("Przelicz optymalizację")
        btn_calc.setProperty("variant", "primary")
        btn_calc.clicked.connect(self._run_optimize)
        opts_row.addWidget(btn_calc)
        lay.addLayout(opts_row)

        self.chart = ComparisonChartWidget()
        lay.addWidget(self.chart)

        self.lbl_metrics = QLabel("Gotowy do przeliczenia.")
        self.lbl_metrics.setStyleSheet("background: #1a202e; padding: 8px 10px; border-radius: 6px; color: #cbd5e1;")
        self.lbl_metrics.setWordWrap(True)
        lay.addWidget(self.lbl_metrics)

        footer = QHBoxLayout()
        footer.addStretch()
        self.btn_apply = QPushButton("Wgraj Main + Left + Right do DSP (RAM)")
        self.btn_apply.setProperty("variant", "success")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._accept_apply)
        footer.addWidget(self.btn_apply)

        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)
        lay.addLayout(footer)

    def _load_single_file(self, target_edit: QPlainTextEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wybierz plik Equalizer APO", "", "Pliki APO (*.txt *.cfg *.eq);;Wszystkie (*.*)")
        if path:
            target_edit.setPlainText(Path(path).read_text(encoding="utf-8", errors="replace"))

    def _load_combined_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wybierz plik Equalizer APO (L + R)", "", "Pliki APO (*.txt *.cfg *.eq);;Wszystkie (*.*)")
        if not path:
            return
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        parsed = apo.parse_apo_text(text)
        chs = parsed["channels"]
        if "L" in chs or "R" in chs:
            if "L" in chs:
                l_flts = [proto.EqFilter.from_dict(f) for f in chs["L"]["all_filters"]]
                self.txt_left.setPlainText(self._filters_to_apo_lines(l_flts, chs["L"]["preamp_db"]))
            if "R" in chs:
                r_flts = [proto.EqFilter.from_dict(f) for f in chs["R"]["all_filters"]]
                self.txt_right.setPlainText(self._filters_to_apo_lines(r_flts, chs["R"]["preamp_db"]))
        else:
            self.txt_left.setPlainText(text)
            self.txt_right.setPlainText(text)

    def _filters_to_apo_lines(self, flts: list[proto.EqFilter], preamp: float) -> str:
        lines = []
        if abs(preamp) >= 0.01:
            lines.append(f"Preamp: {preamp:+.2f} dB")
        for i, f in enumerate(flts, start=1):
            st = "ON" if f.enabled else "OFF"
            lines.append(f"Filter {i}: {st} {f.filter_type} Fc {f.freq_hz} Hz Gain {f.gain_db:+.2f} dB Q {f.q:.3f}")
        return "\n".join(lines)

    def _run_optimize(self) -> None:
        tl = self.txt_left.toPlainText().strip()
        tr = self.txt_right.toPlainText().strip()
        if not tl and not tr:
            QMessageBox.warning(self, "Brak filtrów", "Wklej lub wczytaj filtry APO przynajmniej dla jednego kanału.")
            return
        if not tr:
            tr = tl
        if not tl:
            tl = tr

        pl = apo.parse_apo_text(tl)["channels"]
        pr = apo.parse_apo_text(tr)["channels"]
        ch_l = pl.get("L") or next(iter(pl.values()))
        ch_r = pr.get("R") or next(iter(pr.values()))

        flts_l = [proto.EqFilter.from_dict(f) for f in ch_l["all_filters"]]
        flts_r = [proto.EqFilter.from_dict(f) for f in ch_r["all_filters"]]

        self.lbl_metrics.setText("Trwa optymalizacja biquadów (Main + Left + Right)...")
        QApplication.processEvents()

        try:
            res = eq_opt.optimize_split_lr(
                flts_l,
                flts_r,
                left_preamp_db=float(ch_l["preamp_db"]),
                right_preamp_db=float(ch_r["preamp_db"]),
                max_main_bands=int(self.spin_main_bands.value()),
                main_min_freq_hz=float(self.spin_main_min_hz.value()),
            )
            self.opt_result = res
            self.chart.set_result(res)
            n_m = sum(1 for f in res.main_eq.filters if f.enabled)
            n_l = sum(1 for f in res.left_eq.filters if f.enabled)
            n_r = sum(1 for f in res.right_eq.filters if f.enabled)
            self.lbl_metrics.setText(
                f"Wejście: L={res.input_count_l} filtrów, R={res.input_count_r} filtrów  →  "
                f"Wynik DSP: Main={n_m}/10, Left={n_l}/10, Right={n_r}/10\n"
                f"Dokładność dopasowania:  Lewy RMSE={res.rmse_l_db:.2f} dB (max {res.max_err_l_db:.2f} dB)  |  "
                f"Prawy RMSE={res.rmse_r_db:.2f} dB (max {res.max_err_r_db:.2f} dB)\n"
                f"Zalecany 1:Pre Gain (headroom): {res.recommended_pre_gain_db:+.2f} dB"
            )
            self.btn_apply.setEnabled(True)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd optymalizacji", str(exc))

    def _accept_apply(self) -> None:
        self.apply_pregain = self.chk_auto_pregain.isChecked()
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("BP1048 DSP Workbench (PySide6)")
        self.resize(1340, 820)

        self.device = ArylicDspDevice()
        self.full_state: dict[str, Any] | None = None
        self.selected_eq_id: int | None = None
        self.eq_draft: dict[str, Any] | None = None
        self._updating_eq_ui = False

        self._build_ui()
        self._load_state()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 10, 12, 8)
        root.setSpacing(10)

        # --- Top Bar ---
        topbar = QHBoxLayout()
        self.conn_dot = QLabel("●")
        self.conn_dot.setStyleSheet("color: #f59e0b; font-size: 16px;")
        topbar.addWidget(self.conn_dot)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        lbl_title = QLabel("BP1048 DSP Workbench")
        lbl_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.lbl_device = QLabel("Łączenie z urządzeniem USB HID...")
        self.lbl_device.setStyleSheet("color: #93a0b8; font-size: 12px;")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_device)
        topbar.addLayout(title_col)
        topbar.addStretch()

        btn_refresh = QPushButton("Odśwież")
        btn_refresh.clicked.connect(self._load_state)
        topbar.addWidget(btn_refresh)

        btn_backup = QPushButton("Backup JSON")
        btn_backup.clicked.connect(self._backup_json)
        topbar.addWidget(btn_backup)

        btn_restore = QPushButton("Przywróć JSON")
        btn_restore.clicked.connect(self._restore_json)
        topbar.addWidget(btn_restore)

        btn_flash = QPushButton("Zapisz do Flash")
        btn_flash.setProperty("variant", "warning")
        btn_flash.clicked.connect(self._save_flash)
        topbar.addWidget(btn_flash)

        root.addLayout(topbar)

        # --- Presets Bar (User DSP presets + Built-in EQ presets) ---
        preset_bar = QHBoxLayout()
        preset_bar.addWidget(QLabel("Preset DSP (całość):"))
        self.combo_user_preset = QComboBox()
        self.combo_user_preset.setMinimumWidth(220)
        preset_bar.addWidget(self.combo_user_preset)

        btn_load_preset = QPushButton("Wczytaj")
        btn_load_preset.setProperty("variant", "primary")
        btn_load_preset.clicked.connect(self._load_selected_user_preset)
        preset_bar.addWidget(btn_load_preset)

        btn_save_preset = QPushButton("Zapisz jako...")
        btn_save_preset.clicked.connect(self._save_current_as_preset)
        preset_bar.addWidget(btn_save_preset)

        btn_del_preset = QPushButton("Usuń")
        btn_del_preset.clicked.connect(self._delete_selected_user_preset)
        preset_bar.addWidget(btn_del_preset)

        preset_bar.addSpacing(16)
        preset_bar.addWidget(QLabel("Preset EQ (wbudowany):"))
        self.combo_eq_preset = QComboBox()
        self.combo_eq_preset.setMinimumWidth(190)
        for pname in preset_mgr.BUILTIN_EQ_PRESETS:
            self.combo_eq_preset.addItem(pname)
        preset_bar.addWidget(self.combo_eq_preset)

        btn_apply_eq_preset = QPushButton("Załaduj do EQ")
        btn_apply_eq_preset.clicked.connect(self._apply_builtin_eq_preset)
        preset_bar.addWidget(btn_apply_eq_preset)
        preset_bar.addStretch()

        root.addLayout(preset_bar)

        # --- Tabs ---
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_tab_eq_and_gains()
        self._build_tab_io()
        self._build_tab_fx()

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

    # -----------------------------------------------------------------------
    # TAB 1: Compact Gains Bar (top) + EQ & Chart (full width below)
    # -----------------------------------------------------------------------
    def _build_tab_eq_and_gains(self) -> None:
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setContentsMargins(8, 6, 8, 8)
        tab_layout.setSpacing(8)

        # TOP: Compact Gains bar ABOVE channel selector (no sliders, no Mute, 0.1 dB scroll)
        gains_box = QGroupBox("Gainy DSP (najedź i użyj rolki myszy: krok 0,1 dB — zapis na żywo)")
        gains_box_lay = QVBoxLayout(gains_box)
        gains_box_lay.setContentsMargins(8, 8, 8, 6)
        self.gains_grid = QGridLayout()
        self.gains_grid.setHorizontalSpacing(10)
        self.gains_grid.setVerticalSpacing(6)
        gains_box_lay.addLayout(self.gains_grid)
        tab_layout.addWidget(gains_box)

        # Channel pills + APO actions
        ch_bar = QHBoxLayout()
        self.eq_channel_bar = QHBoxLayout()
        self.eq_channel_group = QButtonGroup(self)
        self.eq_channel_group.setExclusive(True)
        ch_bar.addLayout(self.eq_channel_bar)
        ch_bar.addStretch()

        btn_imp_apo = QPushButton("Import APO (.txt)")
        btn_imp_apo.setProperty("variant", "primary")
        btn_imp_apo.clicked.connect(self._open_apo_import)
        ch_bar.addWidget(btn_imp_apo)

        btn_smart_split = QPushButton("Rozłóż >10 filtrów (Main+L+R)")
        btn_smart_split.setProperty("variant", "success")
        btn_smart_split.setToolTip("Rozkłada np. 15–30 filtrów L i R z APO na Main EQ (10) + Left EQ (10) + Right EQ (10)")
        btn_smart_split.clicked.connect(self._open_smart_split_apo)
        ch_bar.addWidget(btn_smart_split)

        btn_exp_single = QPushButton("Eksport kanału APO")
        btn_exp_single.clicked.connect(self._export_single_apo)
        ch_bar.addWidget(btn_exp_single)

        btn_exp_both = QPushButton("Eksport L+R + Gainy (1 plik APO)")
        btn_exp_both.setProperty("variant", "primary")
        btn_exp_both.clicked.connect(self._export_combined_apo)
        ch_bar.addWidget(btn_exp_both)

        tab_layout.addLayout(ch_bar)

        # BOTTOM: Horizontal splitter — Tall Chart on LEFT, Compact Filter Table on RIGHT
        eq_splitter = QSplitter(Qt.Orientation.Horizontal)
        tab_layout.addWidget(eq_splitter, 1)

        # LEFT: Chart + Controls
        chart_box = QGroupBox("Charakterystyka częstotliwościowa")
        chart_lay = QVBoxLayout(chart_box)
        chart_lay.setSpacing(8)

        tb1 = QHBoxLayout()
        self.chk_eq_enabled = QCheckBox("Blok EQ aktywny")
        self.chk_eq_enabled.toggled.connect(self._on_eq_header_changed)
        tb1.addWidget(self.chk_eq_enabled)

        tb1.addWidget(QLabel("PreGain:"))
        self.spin_pregain = PlusMinusSpin(
            is_float=True, minimum=-24.0, maximum=12.0, step=0.01, decimals=2, suffix=" dB", spin_width=72, btn_size=24
        )
        self.spin_pregain.valueChanged.connect(self._on_eq_header_changed)
        tb1.addWidget(self.spin_pregain)

        self.chk_show_sum = QCheckBox("Pokaż sumę z Main EQ")
        self.chk_show_sum.setChecked(True)
        self.chk_show_sum.toggled.connect(self._refresh_eq_chart_and_badge)
        tb1.addWidget(self.chk_show_sum)
        tb1.addStretch()
        chart_lay.addLayout(tb1)

        self.eq_chart = EqChartWidget()
        chart_lay.addWidget(self.eq_chart, 1)

        tb2 = QHBoxLayout()
        btn_copy_lr = QPushButton("Kopiuj L ↔ R")
        btn_copy_lr.clicked.connect(self._copy_lr)
        tb2.addWidget(btn_copy_lr)

        btn_reset_eq = QPushButton("Wyzeruj EQ")
        btn_reset_eq.clicked.connect(self._reset_eq)
        tb2.addWidget(btn_reset_eq)

        tb2.addStretch()

        btn_apply_eq = QPushButton("Zastosuj EQ do DSP (RAM)")
        btn_apply_eq.setProperty("variant", "success")
        btn_apply_eq.clicked.connect(self._apply_eq)
        tb2.addWidget(btn_apply_eq)
        chart_lay.addLayout(tb2)

        eq_splitter.addWidget(chart_box)

        # RIGHT: Compact narrow 10-band EQ table + Add Filter button
        filters_box = QGroupBox("Filtry EQ (10 pasm)")
        filters_lay = QVBoxLayout(filters_box)
        filters_lay.setContentsMargins(6, 10, 6, 6)
        filters_lay.setSpacing(6)

        f_hdr = QHBoxLayout()
        self.lbl_active_bands = QLabel("0 / 10 pasm")
        self.lbl_active_bands.setStyleSheet("color: #93c5fd; font-weight: 600;")
        f_hdr.addWidget(self.lbl_active_bands)
        f_hdr.addStretch()

        btn_add_flt = QPushButton("+ Dodaj filtr (upchnij w 10)")
        btn_add_flt.setProperty("variant", "primary")
        btn_add_flt.setToolTip("Dodaj nowy filtr; jeśli wszystkie 10 pasm jest zajętych, przeliczy i upchnie całość w 10 pasmach")
        btn_add_flt.clicked.connect(self._add_and_fit_filter)
        f_hdr.addWidget(btn_add_flt)
        filters_lay.addLayout(f_hdr)

        self.eq_table = QTableWidget(10, 6)
        self.eq_table.setHorizontalHeaderLabels(["#", "ON", "Typ", "Częst. (Hz)", "Q", "Gain (dB)"])
        self.eq_table.verticalHeader().setVisible(False)
        self.eq_table.verticalHeader().setDefaultSectionSize(30)
        self.eq_table.setAlternatingRowColors(True)
        hdr = self.eq_table.horizontalHeader()
        for col in range(6):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setStretchLastSection(False)
        filters_lay.addWidget(self.eq_table, 1)

        filters_box.setMinimumWidth(520)
        filters_box.setMaximumWidth(575)
        eq_splitter.addWidget(filters_box)
        eq_splitter.setStretchFactor(0, 3)
        eq_splitter.setStretchFactor(1, 2)

        self.tabs.addTab(tab, "Filtry EQ, Gainy && Equalizer APO")

    # -----------------------------------------------------------------------
    # TAB 2: I/O & Extension Modes (SPDIF IN / OUT)
    # -----------------------------------------------------------------------
    def _build_tab_io(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.io_container = QWidget()
        self.io_layout = QVBoxLayout(self.io_container)
        self.io_layout.setSpacing(12)
        scroll.setWidget(self.io_container)
        lay.addWidget(scroll)

        self.tabs.addTab(tab, "Tryby pracy i dodatki (SPDIF / I/O)")

    # -----------------------------------------------------------------------
    # TAB 3: Delay & Effects
    # -----------------------------------------------------------------------
    def _build_tab_fx(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.fx_container = QWidget()
        self.fx_layout = QGridLayout(self.fx_container)
        self.fx_layout.setSpacing(12)
        scroll.setWidget(self.fx_container)
        lay.addWidget(scroll)

        self.tabs.addTab(tab, "Opóźnienie (Delay) i Efekty")

    # -----------------------------------------------------------------------
    # Data loading & helpers
    # -----------------------------------------------------------------------
    def _effects_by_type(self, *types: int) -> list[dict[str, Any]]:
        if not self.full_state:
            return []
        return [e for e in self.full_state["effects"] if e["effect_type"] in types]

    def _find_effect(self, eid: int | None) -> dict[str, Any] | None:
        if not self.full_state or eid is None:
            return None
        for e in self.full_state["effects"]:
            if e["effect_id"] == eid:
                return e
        return None

    def _load_state(self) -> None:
        try:
            self.conn_dot.setStyleSheet("color: #f59e0b; font-size: 16px;")
            self.lbl_device.setText("Odczytywanie stanu DSP...")
            QApplication.processEvents()

            if not self.device.connected:
                self.device.open()
            self.full_state = self.device.read_all()

            d = self.full_state["device"]
            self.conn_dot.setStyleSheet("color: #10b981; font-size: 16px;")
            self.lbl_device.setText(
                f"{d['manufacturer']} {d['product']} (VID:0x{d['vendor_id']:04X} PID:0x{d['product_id']:04X}) • {len(self.full_state['effects'])} bloków DSP"
            )

            eqs = self._effects_by_type(proto.TYPE_EQ)
            if self.selected_eq_id is None or not any(e["effect_id"] == self.selected_eq_id for e in eqs):
                left = next((e for e in eqs if "left" in e["name"].lower()), None)
                self.selected_eq_id = (left or eqs[0])["effect_id"] if eqs else None

            self.eq_draft = None
            self._render_all()
            self.status_bar.showMessage("Połączono z urządzeniem i odczytano stan DSP.", 4000)
        except Exception as exc:
            self.conn_dot.setStyleSheet("color: #ef4444; font-size: 16px;")
            self.lbl_device.setText(f"Błąd połączenia: {exc}")
            self.status_bar.showMessage(f"Błąd: {exc}", 6000)
            QMessageBox.critical(self, "Błąd połączenia USB HID", str(exc))

    def _render_all(self) -> None:
        self._refresh_user_presets_combo()
        self._render_eq_section()
        self._render_gains_panel()
        self._render_io_tab()
        self._render_fx_tab()

    # -----------------------------------------------------------------------
    # Presets (User DSP presets + Built-in EQ presets)
    # -----------------------------------------------------------------------
    def _refresh_user_presets_combo(self) -> None:
        current_path = self.combo_user_preset.currentData()
        self.combo_user_preset.clear()
        items = preset_mgr.list_user_presets()
        if not items:
            self.combo_user_preset.addItem("(brak zapisanych presetów)", None)
        else:
            for item in items:
                self.combo_user_preset.addItem(item["name"], item["path"])
            if current_path:
                idx = self.combo_user_preset.findData(current_path)
                if idx >= 0:
                    self.combo_user_preset.setCurrentIndex(idx)

    def _save_current_as_preset(self) -> None:
        if not self.full_state:
            return
        name, ok = QInputDialog.getText(self, "Zapisz preset DSP", "Nazwa presetu (np. Biurko - korekcja, Wieczór):")
        if not ok or not name.strip():
            return
        try:
            fresh = self.device.read_all()
            path = preset_mgr.save_user_preset(name.strip(), fresh)
            self._refresh_user_presets_combo()
            idx = self.combo_user_preset.findData(str(path))
            if idx >= 0:
                self.combo_user_preset.setCurrentIndex(idx)
            self.status_bar.showMessage(f"Zapisano preset '{name.strip()}' ({path.name}).", 4500)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu presetu", str(exc))

    def _load_selected_user_preset(self) -> None:
        path = self.combo_user_preset.currentData()
        if not path:
            QMessageBox.information(self, "Presety", "Najpierw zapisz swój preset przyciskiem 'Zapisz jako...'.")
            return
        try:
            data = preset_mgr.load_user_preset(path)
            effects = data.get("effects", [])
            restored = 0
            for item in effects:
                eid = int(item["effect_id"])
                etype = int(item["effect_type"])
                st = item.get("state", {})
                if etype == proto.TYPE_EQ:
                    self.device.write_eq(eid, proto.EqState.from_dict(st))
                    restored += 1
                elif etype == proto.TYPE_GAIN:
                    self.device.write_gain(eid, st.get("enabled", False), st.get("mute", False), st.get("gain_db", 0.0))
                    restored += 1
                elif etype == proto.TYPE_DELAY:
                    self.device.write_delay(eid, st.get("enabled", False), st.get("delay_l_ms", 0), st.get("delay_r_ms", 0), st.get("hq", True))
                    restored += 1
                elif etype == proto.TYPE_VIRTUAL_BASS:
                    self.device.write_virtual_bass(eid, st.get("enabled", False), st.get("cutoff_hz", 50), st.get("intensity", 30), st.get("enhanced", False))
                    restored += 1
            self._load_state()
            self.status_bar.showMessage(f"Wczytano preset '{data.get('preset_name', Path(path).stem)}' ({restored} bloków).", 5000)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wczytywania presetu", str(exc))

    def _delete_selected_user_preset(self) -> None:
        path = self.combo_user_preset.currentData()
        if not path:
            return
        name = self.combo_user_preset.currentText()
        if QMessageBox.question(self, "Usuń preset", f"Usunąć preset '{name}'?") != QMessageBox.StandardButton.Yes:
            return
        preset_mgr.delete_user_preset(path)
        self._refresh_user_presets_combo()
        self.status_bar.showMessage(f"Usunięto preset '{name}'.", 3500)

    def _apply_builtin_eq_preset(self) -> None:
        if self.selected_eq_id is None:
            return
        pname = self.combo_eq_preset.currentText()
        preset_eq = preset_mgr.BUILTIN_EQ_PRESETS.get(pname)
        if not preset_eq:
            return
        self.eq_draft = copy.deepcopy(preset_eq)
        self.eq_draft["_eid"] = self.selected_eq_id
        self._render_eq_section()
        self.status_bar.showMessage(
            f"Załadowano preset EQ '{pname}' do edytora (kliknij 'Zastosuj EQ do DSP', aby wysłać).", 5000
        )

    # -----------------------------------------------------------------------
    # Render EQ
    # -----------------------------------------------------------------------
    def _clear_layout(self, layout: Any) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _render_eq_section(self) -> None:
        self._clear_layout(self.eq_channel_bar)
        for btn in list(self.eq_channel_group.buttons()):
            self.eq_channel_group.removeButton(btn)

        eqs = self._effects_by_type(proto.TYPE_EQ)
        for e in eqs:
            btn = QPushButton(f"{e['name']} ({e['state']['active_count']}/10)")
            btn.setCheckable(True)
            btn.setProperty("pill", "true")
            if e["effect_id"] == self.selected_eq_id:
                btn.setChecked(True)
            eid = e["effect_id"]
            btn.clicked.connect(lambda _checked=False, target_id=eid: self._select_eq_channel(target_id))
            self.eq_channel_group.addButton(btn)
            self.eq_channel_bar.addWidget(btn)

        current = self._find_effect(self.selected_eq_id)
        if not current:
            return
        if self.eq_draft is None or self.eq_draft.get("_eid") != self.selected_eq_id:
            self.eq_draft = copy.deepcopy(current["state"])
            self.eq_draft["_eid"] = self.selected_eq_id

        self._updating_eq_ui = True
        self.chk_eq_enabled.setChecked(bool(self.eq_draft["enabled"]))
        self.spin_pregain.setValue(float(self.eq_draft["pre_gain_db"]))
        self._populate_eq_table()
        self._updating_eq_ui = False
        self._refresh_eq_chart_and_badge()

    def _select_eq_channel(self, eid: int) -> None:
        self.selected_eq_id = eid
        self.eq_draft = None
        self._render_eq_section()

    def _populate_eq_table(self) -> None:
        assert self.eq_draft is not None
        for row, flt in enumerate(self.eq_draft["filters"][:10]):
            lbl = QLabel(f"F{row + 1}")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("font-weight: 700; color: #93c5fd;")
            self.eq_table.setCellWidget(row, 0, lbl)

            chk_wrap = QWidget()
            chk_lay = QHBoxLayout(chk_wrap)
            chk_lay.setContentsMargins(0, 0, 0, 0)
            chk_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk = QCheckBox()
            chk.setChecked(bool(flt["enabled"]))
            chk.toggled.connect(lambda val, r=row: self._on_filter_change(r, "enabled", val))
            chk_lay.addWidget(chk)
            self.eq_table.setCellWidget(row, 1, chk_wrap)

            combo = QComboBox()
            for code, _text in FILTER_TYPE_ITEMS:
                combo.addItem(code, code)
            combo.setFixedWidth(56)
            idx = max(0, combo.findData(flt["type"]))
            combo.setCurrentIndex(idx)
            combo.currentIndexChanged.connect(lambda _i, r=row, cb=combo: self._on_filter_type_change(r, cb.currentData()))
            self.eq_table.setCellWidget(row, 2, combo)

            spin_freq = PlusMinusSpin(
                is_float=False, minimum=10, maximum=24000, step=1, suffix=" Hz", spin_width=64, btn_size=21
            )
            spin_freq.setValue(int(flt["freq_hz"]))
            spin_freq.valueChanged.connect(lambda val, r=row: self._on_filter_change(r, "freq_hz", val))
            self.eq_table.setCellWidget(row, 3, spin_freq)

            spin_q = PlusMinusSpin(
                is_float=True, minimum=0.05, maximum=30.0, step=0.001, decimals=3, spin_width=58, btn_size=21
            )
            spin_q.setValue(float(flt["q"]))
            spin_q.valueChanged.connect(lambda val, r=row: self._on_filter_change(r, "q", val))
            self.eq_table.setCellWidget(row, 4, spin_q)

            spin_gain = PlusMinusSpin(
                is_float=True, minimum=-24.0, maximum=24.0, step=0.01, decimals=2, suffix=" dB", spin_width=64, btn_size=21
            )
            spin_gain.setValue(float(flt["gain_db"]))
            no_gain = flt["type"] in ("LP", "HP", "BP", "NH")
            spin_gain.setEnabled(not no_gain)
            spin_gain.valueChanged.connect(lambda val, r=row: self._on_filter_change(r, "gain_db", val))
            self.eq_table.setCellWidget(row, 5, spin_gain)

    def _on_eq_header_changed(self) -> None:
        if self._updating_eq_ui or not self.eq_draft:
            return
        self.eq_draft["enabled"] = self.chk_eq_enabled.isChecked()
        self.eq_draft["pre_gain_db"] = float(self.spin_pregain.value())
        self._refresh_eq_chart_and_badge()

    def _on_filter_change(self, row: int, key: str, value: Any) -> None:
        if self._updating_eq_ui or not self.eq_draft:
            return
        self.eq_draft["filters"][row][key] = value
        self._refresh_eq_chart_and_badge()

    def _on_filter_type_change(self, row: int, ftype: str) -> None:
        if self._updating_eq_ui or not self.eq_draft:
            return
        self.eq_draft["filters"][row]["type"] = ftype
        gain_widget = self.eq_table.cellWidget(row, 5)
        if gain_widget is not None:
            gain_widget.setEnabled(ftype not in ("LP", "HP", "BP", "NH"))
        self._refresh_eq_chart_and_badge()

    def _refresh_eq_chart_and_badge(self) -> None:
        if not self.eq_draft:
            return
        cnt = sum(1 for f in self.eq_draft["filters"] if f.get("enabled"))
        self.lbl_active_bands.setText(f"{cnt} / 10 aktywnych pasm")

        overlays: list[tuple[str, str, bool, list[dict[str, Any]]]] = []
        if self.chk_show_sum.isChecked() and self.full_state:
            eqs = self._effects_by_type(proto.TYPE_EQ)
            current = self._find_effect(self.selected_eq_id)
            main_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
            if current and main_eff:
                cur_name = current["name"].lower()
                if "main" in cur_name:
                    # Editing Main EQ: show resulting Main+Left and Main+Right
                    left_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
                    right_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
                    if left_eff:
                        overlays.append(("Main + Left", "#10b981", True, [self.eq_draft, left_eff["state"]]))
                    if right_eff:
                        overlays.append(("Main + Right", "#ef4444", True, [self.eq_draft, right_eff["state"]]))
                else:
                    # Editing Left / Right / Mono: show Main EQ (gray dashed) and Main + Channel sum (amber dashed)
                    main_st = main_eff["state"]
                    overlays.append(("Main EQ", "#64748b", True, [main_st]))
                    overlays.append((f"Suma: Main + {current['name']}", "#f59e0b", True, [main_st, self.eq_draft]))

        self.eq_chart.set_eq_state(self.eq_draft, overlays=overlays)

    def _add_and_fit_filter(self) -> None:
        if not self.eq_draft or self.selected_eq_id is None:
            return
        active_cnt = sum(1 for f in self.eq_draft["filters"] if f.get("enabled"))
        dlg = AddFilterFitDialog(active_cnt, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_flt = dlg.get_filter()

        if active_cnt < 10:
            # Place directly into first disabled slot
            for i, f in enumerate(self.eq_draft["filters"]):
                if not f.get("enabled"):
                    self.eq_draft["filters"][i] = new_flt.to_dict()
                    break
            self.eq_draft["enabled"] = True
            self._render_eq_section()
            self.status_bar.showMessage("Dodano nowy filtr w wolny slot (kliknij 'Zastosuj EQ do DSP', aby wysłać).", 4500)
            return

        # All 10 bands are full: combine all 11 filters and re-fit into 10 bands!
        self.status_bar.showMessage("Przeliczanie 11 filtrów i upychanie w 10 pasmach DSP...")
        QApplication.processEvents()
        try:
            all_11 = [proto.EqFilter.from_dict(f) for f in self.eq_draft["filters"] if f.get("enabled")]
            all_11.append(new_flt)
            freqs = eq_opt.DEFAULT_FREQS
            target_db = eq_opt.eval_filter_list_db(all_11, 0.0, freqs)
            fitted_state, fitted_curve = eq_opt.fit_peq_bank(target_db, freqs, max_bands=10, stop_tol_db=0.05)
            fitted_state.pre_gain_db = float(self.eq_draft.get("pre_gain_db", 0.0))
            err = fitted_curve - target_db
            rmse = float((err ** 2).mean() ** 0.5)
            max_e = float(abs(err).max())

            self.eq_draft = fitted_state.to_dict()
            self.eq_draft["_eid"] = self.selected_eq_id
            self._render_eq_section()
            self.status_bar.showMessage(
                f"Upchnięto 11 filtrów w 10 pasmach (RMSE={rmse:.2f} dB, max={max_e:.2f} dB). Kliknij 'Zastosuj EQ do DSP', aby wysłać.",
                7000,
            )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd przeliczania filtrów", str(exc))

    def _apply_eq(self) -> None:
        if not self.eq_draft or self.selected_eq_id is None:
            return
        try:
            eq_obj = proto.EqState.from_dict(self.eq_draft)
            updated = self.device.write_eq(self.selected_eq_id, eq_obj)
            eff = self._find_effect(self.selected_eq_id)
            if eff:
                eff["state"] = updated
            self.eq_draft = copy.deepcopy(updated)
            self.eq_draft["_eid"] = self.selected_eq_id
            self._render_eq_section()
            self.status_bar.showMessage(f"Zastosowano {eff['name'] if eff else ''} w DSP (RAM).", 4000)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu EQ", str(exc))

    def _reset_eq(self) -> None:
        if not self.eq_draft:
            return
        self.eq_draft["pre_gain_db"] = 0.0
        self.eq_draft["filters"] = [
            {"enabled": False, "type": "PK", "freq_hz": 1000, "q": 0.707, "gain_db": 0.0} for _ in range(10)
        ]
        self._render_eq_section()
        self.status_bar.showMessage("Wyzerowano tabelę EQ (kliknij 'Zastosuj EQ do DSP', aby wysłać).", 4000)

    def _copy_lr(self) -> None:
        eqs = self._effects_by_type(proto.TYPE_EQ)
        left = next((e for e in eqs if "left" in e["name"].lower()), None)
        right = next((e for e in eqs if "right" in e["name"].lower()), None)
        if not left or not right or not self.eq_draft:
            QMessageBox.warning(self, "Kopiuj L ↔ R", "Brak pary kanałów Left/Right EQ.")
            return
        target = right if self.selected_eq_id == left["effect_id"] else left
        ans = QMessageBox.question(self, "Kopiuj L ↔ R", f"Skopiować bieżące filtry do '{target['name']}' i wgrać do DSP?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            updated = self.device.write_eq(target["effect_id"], proto.EqState.from_dict(self.eq_draft))
            target["state"] = updated
            self._render_eq_section()
            self.status_bar.showMessage(f"Skopiowano filtry do {target['name']}.", 4000)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd kopiowania", str(exc))

    # -----------------------------------------------------------------------
    # Render compact Gains bar above EQ channels (no sliders, no Mute, 0.1 dB scroll)
    # -----------------------------------------------------------------------
    def _render_gains_panel(self) -> None:
        self._clear_layout(self.gains_grid)
        self._gain_timers: dict[int, QTimer] = {}
        gains = self._effects_by_type(proto.TYPE_GAIN)

        cols = 4
        for idx, g in enumerate(gains):
            st = g["state"]
            short_name = g["name"].replace("Source Pregain - ", "Src: ")

            frame = QFrame()
            frame.setStyleSheet("QFrame { background: #1a202e; border: 1px solid #2b3345; border-radius: 6px; }")
            flay = QHBoxLayout(frame)
            flay.setContentsMargins(8, 5, 8, 5)
            flay.setSpacing(6)

            chk_en = QCheckBox(short_name)
            chk_en.setChecked(bool(st["enabled"]))
            chk_en.setStyleSheet("font-weight: 600; border: none;")

            spin = QDoubleSpinBox()
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setRange(-30.0, 12.0)
            spin.setSingleStep(0.1)
            spin.setDecimals(1)
            spin.setSuffix(" dB")
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            spin.setValue(float(st["gain_db"]))
            spin.setFixedWidth(72)
            spin.setToolTip("Najedź kursorem i obróć rolkę myszy (krok 0,1 dB)")

            btn_plus = QPushButton("+")
            btn_plus.setFixedSize(26, 26)
            btn_plus.setStyleSheet("padding: 0; font-size: 15px; font-weight: 700;")
            btn_plus.setToolTip("+0,1 dB")
            btn_plus.clicked.connect(lambda _=False, sp=spin: sp.stepUp())

            btn_minus = QPushButton("-")
            btn_minus.setFixedSize(26, 26)
            btn_minus.setStyleSheet("padding: 0; font-size: 16px; font-weight: 700;")
            btn_minus.setToolTip("-0,1 dB")
            btn_minus.clicked.connect(lambda _=False, sp=spin: sp.stepDown())

            eid = g["effect_id"]
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(180)
            timer.timeout.connect(
                lambda eff=g, e_id=eid, c_en=chk_en, sp=spin: self._apply_gain(eff, e_id, c_en.isChecked(), float(sp.value()))
            )
            self._gain_timers[eid] = timer

            chk_en.toggled.connect(
                lambda _v, eff=g, e_id=eid, c_en=chk_en, sp=spin: self._apply_gain(eff, e_id, c_en.isChecked(), float(sp.value()))
            )
            spin.valueChanged.connect(lambda _v, t=timer: t.start())

            flay.addWidget(chk_en, 1)
            flay.addWidget(btn_plus)
            flay.addWidget(spin)
            flay.addWidget(btn_minus)
            self.gains_grid.addWidget(frame, idx // cols, idx % cols)

    def _apply_gain(self, eff: dict[str, Any], eid: int, enabled: bool, gain_db: float) -> None:
        try:
            updated = self.device.write_gain(eid, enabled, False, gain_db)
            eff["state"] = updated
            state_str = f"{updated['gain_db']:+.1f} dB" if enabled else "OFF"
            self.status_bar.showMessage(f"Gain {eff['name']}: {state_str}", 2500)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu Gain", str(exc))

    # -----------------------------------------------------------------------
    # Equalizer APO Import / Export (Single + Combined L+R+Gains)
    # -----------------------------------------------------------------------
    def _open_apo_import(self) -> None:
        eqs = self._effects_by_type(proto.TYPE_EQ)
        dlg = ApoImportDialog(eqs, self.selected_eq_id, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.parsed_result:
            return
        channels = dlg.parsed_result["channels"]
        target = dlg.selected_target
        try:
            if target == "AUTO" and ("L" in channels or "R" in channels):
                if "L" in channels:
                    e_l = next((e for e in eqs if "left" in e["name"].lower()), None)
                    if e_l:
                        e_l["state"] = self.device.write_eq(e_l["effect_id"], proto.EqState.from_dict(channels["L"]["eq_state"]))
                if "R" in channels:
                    e_r = next((e for e in eqs if "right" in e["name"].lower()), None)
                    if e_r:
                        e_r["state"] = self.device.write_eq(e_r["effect_id"], proto.EqState.from_dict(channels["R"]["eq_state"]))
                self.status_bar.showMessage("Wgrano filtry Equalizer APO na kanały Left / Right!", 5000)
            else:
                target_id = self.selected_eq_id if target == "AUTO" else int(target)
                assert target_id is not None
                first_ch = next(iter(channels.values()))
                eff = self._find_effect(target_id)
                updated = self.device.write_eq(target_id, proto.EqState.from_dict(first_ch["eq_state"]))
                if eff:
                    eff["state"] = updated
                self.selected_eq_id = target_id
                self.status_bar.showMessage(f"Wgrano {first_ch['filter_count']} filtrów APO do {eff['name'] if eff else target_id}.", 5000)
            self.eq_draft = None
            self._render_eq_section()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd importu APO", str(exc))

    def _open_smart_split_apo(self) -> None:
        dlg = SmartSplitApoDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.opt_result:
            return
        res = dlg.opt_result
        eqs = self._effects_by_type(proto.TYPE_EQ)
        gains = self._effects_by_type(proto.TYPE_GAIN)
        main_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
        left_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
        right_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
        pre_gain_eff = next((g for g in gains if g["name"].lower() == "pre gain"), None)
        post_gain_eff = next((g for g in gains if g["name"].lower() == "post gain"), None)

        try:
            if main_eff:
                main_eff["state"] = self.device.write_eq(main_eff["effect_id"], res.main_eq)
            if left_eff:
                left_eff["state"] = self.device.write_eq(left_eff["effect_id"], res.left_eq)
            if right_eff:
                right_eff["state"] = self.device.write_eq(right_eff["effect_id"], res.right_eq)
            if dlg.apply_pregain:
                if pre_gain_eff:
                    pre_gain_eff["state"] = self.device.write_gain(
                        pre_gain_eff["effect_id"],
                        enabled=abs(res.recommended_pre_gain_db) >= 0.05,
                        mute=False,
                        gain_db=res.recommended_pre_gain_db,
                    )
                if post_gain_eff:
                    comp_db = min(12.0, max(0.0, -res.recommended_pre_gain_db))
                    post_gain_eff["state"] = self.device.write_gain(
                        post_gain_eff["effect_id"],
                        enabled=comp_db >= 0.05,
                        mute=False,
                        gain_db=comp_db,
                    )
            self.eq_draft = None
            self._render_all()
            self.status_bar.showMessage(
                f"Wgrano zoptymalizowany układ Main + Left + Right (RMSE L={res.rmse_l_db:.2f} dB, R={res.rmse_r_db:.2f} dB)!",
                7000,
            )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wgrywania Main+L+R", str(exc))

    def _export_single_apo(self) -> None:
        eff = self._find_effect(self.selected_eq_id)
        if not eff or not self.eq_draft:
            return
        default_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in eff["name"]) + ".txt"
        path, _ = QFileDialog.getSaveFileName(self, "Eksport kanału do Equalizer APO", default_name, "Equalizer APO (*.txt)")
        if not path:
            return
        txt = apo.export_apo_text(proto.EqState.from_dict(self.eq_draft), title=eff["raw_name"])
        Path(path).write_text(txt, encoding="utf-8")
        self.status_bar.showMessage(f"Wyeksportowano {eff['name']} do {path}", 5000)

    def _export_combined_apo(self) -> None:
        eqs = self._effects_by_type(proto.TYPE_EQ)
        gains = self._effects_by_type(proto.TYPE_GAIN)
        left_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
        right_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
        main_eff = next((e for e in eqs if "main" in e["name"].lower()), None)

        left_state = proto.EqState.from_dict(
            self.eq_draft if (left_eff and self.selected_eq_id == left_eff["effect_id"] and self.eq_draft) else left_eff["state"]
        ) if left_eff else None
        right_state = proto.EqState.from_dict(
            self.eq_draft if (right_eff and self.selected_eq_id == right_eff["effect_id"] and self.eq_draft) else right_eff["state"]
        ) if right_eff else None
        main_state = proto.EqState.from_dict(
            self.eq_draft if (main_eff and self.selected_eq_id == main_eff["effect_id"] and self.eq_draft) else main_eff["state"]
        ) if main_eff else None

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Eksport L+R + Gainy do jednego pliku Equalizer APO",
            "arylic_LR_gains_apo.txt",
            "Equalizer APO (*.txt)",
        )
        if not path:
            return
        txt = apo.export_combined_apo_text(left_state, right_state, gains=gains, main_state=main_state)
        Path(path).write_text(txt, encoding="utf-8")
        self.status_bar.showMessage(f"Wyeksportowano oba kanały (L+R) i Gainy do {path}", 5000)

    # -----------------------------------------------------------------------
    # Render Tab 2: I/O & Extension Modes
    # -----------------------------------------------------------------------
    def _render_io_tab(self) -> None:
        self._clear_layout(self.io_layout)
        blocks = self._effects_by_type(*proto.USER_EFFECT_TYPES)

        spdif_block = next((b for b in blocks if "spdif" in b["name"].lower()), None)
        if spdif_block and spdif_block["state"].get("params"):
            p0 = spdif_block["state"]["params"][0]
            cur_label = p0.get("value_label", "")
            hero = QGroupBox(f"Złącze optyczne (PIN: SPDIF) — aktualnie: {cur_label}")
            hlay = QVBoxLayout(hero)
            note = QLabel(
                "Wybierz, jaki moduł optyczny podłączasz do złącza rozszerzeń. "
                "Po zmianie kliknij 'Zapisz do Flash' i zrestartuj zasilanie wzmacniacza."
            )
            note.setWordWrap(True)
            note.setStyleSheet("color: #93a0b8;")
            hlay.addWidget(note)

            tiles_row = QHBoxLayout()
            tiles = [
                ("SPDIF IN", "Wejście optyczne (SPDIF IN)\nPłytka SPDIF Input (TV / PC → Arylic)"),
                ("SPDIF OUT", "Wyjście optyczne (SPDIF OUT)\nPłytka SPDIF Output (Arylic → zewnętrzny DAC)"),
                ("NOT USED", "Wyłączone (NOT USED)\nBrak podłączonej płytki optycznej"),
            ]
            for opt_label, caption in tiles:
                btn = QPushButton(caption)
                btn.setProperty("tile", "true")
                btn.setProperty("active", "true" if cur_label == opt_label else "false")
                btn.clicked.connect(
                    lambda _=False, blk=spdif_block, lbl=opt_label, opts=p0["options"]: self._set_spdif_mode(blk, lbl, opts)
                )
                tiles_row.addWidget(btn)
            hlay.addLayout(tiles_row)
            self.io_layout.addWidget(hero)

        grid = QGridLayout()
        grid.setSpacing(12)
        for idx, b in enumerate(blocks):
            st = b["state"]
            box = QGroupBox(f"{b['name']}  ({b['effect_id_hex']})")
            blay = QVBoxLayout(box)

            chk_en = QCheckBox("Blok aktywny")
            chk_en.setChecked(bool(st.get("enabled", False)))
            blay.addWidget(chk_en)

            param_widgets: list[tuple[int, str, Any]] = []
            for p in st.get("params", []):
                row = QHBoxLayout()
                row.addWidget(QLabel(p["name"] + ":"))
                if p["type"] == "select":
                    cb = QComboBox()
                    for oi, opt in enumerate(p.get("options", [])):
                        cb.addItem(f"{oi}: {opt}", oi)
                    cb.setCurrentIndex(int(p["value"]))
                    row.addWidget(cb, 1)
                    param_widgets.append((int(p["selector"]), "select", cb))
                elif p["type"] == "bool":
                    cb_b = QCheckBox()
                    cb_b.setChecked(bool(p["value"]))
                    row.addWidget(cb_b)
                    row.addStretch()
                    param_widgets.append((int(p["selector"]), "bool", cb_b))
                blay.addLayout(row)

            btn_apply = QPushButton("Zastosuj")
            btn_apply.setProperty("variant", "primary")
            btn_apply.clicked.connect(
                lambda _=False, blk=b, c_en=chk_en, pws=param_widgets: self._apply_user_block(blk, c_en.isChecked(), pws)
            )
            blay.addWidget(btn_apply, alignment=Qt.AlignmentFlag.AlignRight)
            grid.addWidget(box, idx // 2, idx % 2)

        self.io_layout.addLayout(grid)
        self.io_layout.addStretch()

    def _set_spdif_mode(self, block: dict[str, Any], target_label: str, options: list[str]) -> None:
        if target_label not in options:
            QMessageBox.warning(self, "SPDIF", f"Opcja '{target_label}' nie jest dostępna.")
            return
        idx = options.index(target_label)
        try:
            block["state"] = self.device.write_user_effect(block["effect_id"], True, {1: idx})
            self._render_io_tab()
            self.status_bar.showMessage(
                f"Ustawiono PIN: SPDIF → {target_label}. Kliknij 'Zapisz do Flash' i zrestartuj zasilanie!", 7000
            )
        except Exception as exc:
            QMessageBox.critical(self, "Błąd ustawiania SPDIF", str(exc))

    def _apply_user_block(self, block: dict[str, Any], enabled: bool, param_widgets: list[tuple[int, str, Any]]) -> None:
        pmap: dict[int, int] = {}
        for sel, ptype, widget in param_widgets:
            if ptype == "select":
                pmap[sel] = int(widget.currentData())
            elif ptype == "bool":
                pmap[sel] = 1 if widget.isChecked() else 0
        try:
            block["state"] = self.device.write_user_effect(block["effect_id"], enabled, pmap)
            self._render_io_tab()
            self.status_bar.showMessage(f"Zaktualizowano {block['name']} w RAM.", 4000)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu I/O", str(exc))

    # -----------------------------------------------------------------------
    # Render Tab 3: Delay & Effects
    # -----------------------------------------------------------------------
    def _render_fx_tab(self) -> None:
        self._clear_layout(self.fx_layout)
        row_idx = 0

        for d in self._effects_by_type(proto.TYPE_DELAY):
            st = d["state"]
            box = QGroupBox(f"{d['name']} ({d['effect_id_hex']})")
            lay = QGridLayout(box)
            chk_en = QCheckBox("Aktywny")
            chk_en.setChecked(bool(st["enabled"]))
            sp_l = QSpinBox()
            sp_l.setRange(0, 500)
            sp_l.setSuffix(" ms")
            sp_l.setValue(int(st["delay_l_ms"]))
            sp_r = QSpinBox()
            sp_r.setRange(0, 500)
            sp_r.setSuffix(" ms")
            sp_r.setValue(int(st["delay_r_ms"]))
            chk_hq = QCheckBox("HQ Mode")
            chk_hq.setChecked(bool(st["hq"]))
            btn = QPushButton("Zastosuj")
            btn.setProperty("variant", "primary")
            btn.clicked.connect(
                lambda _=False, eff=d, ce=chk_en, sl=sp_l, sr=sp_r, ch=chk_hq: self._apply_delay(
                    eff, ce.isChecked(), sl.value(), sr.value(), ch.isChecked()
                )
            )
            lay.addWidget(chk_en, 0, 0, 1, 2)
            lay.addWidget(QLabel("Delay L:"), 1, 0)
            lay.addWidget(sp_l, 1, 1)
            lay.addWidget(QLabel("Delay R:"), 2, 0)
            lay.addWidget(sp_r, 2, 1)
            lay.addWidget(chk_hq, 3, 0)
            lay.addWidget(btn, 3, 1, alignment=Qt.AlignmentFlag.AlignRight)
            self.fx_layout.addWidget(box, row_idx // 2, row_idx % 2)
            row_idx += 1

        for vb in self._effects_by_type(proto.TYPE_VIRTUAL_BASS):
            st = vb["state"]
            box = QGroupBox(f"{vb['name']} ({vb['effect_id_hex']})")
            lay = QGridLayout(box)
            chk_en = QCheckBox("Aktywny")
            chk_en.setChecked(bool(st["enabled"]))
            sp_cut = QSpinBox()
            sp_cut.setRange(30, 300)
            sp_cut.setSuffix(" Hz")
            sp_cut.setValue(int(st["cutoff_hz"]))
            sp_int = QSpinBox()
            sp_int.setRange(0, 100)
            sp_int.setSuffix(" %")
            sp_int.setValue(int(st["intensity"]))
            chk_enh = QCheckBox("Enhanced")
            chk_enh.setChecked(bool(st["enhanced"]))
            btn = QPushButton("Zastosuj")
            btn.setProperty("variant", "primary")
            btn.clicked.connect(
                lambda _=False, eff=vb, ce=chk_en, sc=sp_cut, si=sp_int, ceh=chk_enh: self._apply_vb(
                    eff, ce.isChecked(), sc.value(), si.value(), ceh.isChecked()
                )
            )
            lay.addWidget(chk_en, 0, 0, 1, 2)
            lay.addWidget(QLabel("Cutoff:"), 1, 0)
            lay.addWidget(sp_cut, 1, 1)
            lay.addWidget(QLabel("Intensity:"), 2, 0)
            lay.addWidget(sp_int, 2, 1)
            lay.addWidget(chk_enh, 3, 0)
            lay.addWidget(btn, 3, 1, alignment=Qt.AlignmentFlag.AlignRight)
            self.fx_layout.addWidget(box, row_idx // 2, row_idx % 2)
            row_idx += 1

        # Simple enable toggle cards for MV3D, Stereo Widen, Exciter, DRC
        for eff in self._effects_by_type(proto.TYPE_MV3D_PLUS, proto.TYPE_STEREO_WIDEN, proto.TYPE_EXCITER, proto.TYPE_DRC):
            st = eff["state"]
            box = QGroupBox(f"{eff['name']} ({eff['effect_id_hex']})")
            lay = QHBoxLayout(box)
            chk = QCheckBox("Aktywny")
            chk.setChecked(bool(st.get("enabled", False)))
            chk.toggled.connect(lambda val, e=eff: self._toggle_effect(e, val))
            lay.addWidget(chk)
            lay.addStretch()
            self.fx_layout.addWidget(box, row_idx // 2, row_idx % 2)
            row_idx += 1

        self.fx_layout.setRowStretch(row_idx // 2 + 1, 1)

    def _apply_delay(self, eff: dict[str, Any], en: bool, dl: int, dr: int, hq: bool) -> None:
        try:
            eff["state"] = self.device.write_delay(eff["effect_id"], en, dl, dr, hq)
            self.status_bar.showMessage(f"Zaktualizowano {eff['name']}.", 3500)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd Delay", str(exc))

    def _apply_vb(self, eff: dict[str, Any], en: bool, cut: int, inten: int, enh: bool) -> None:
        try:
            eff["state"] = self.device.write_virtual_bass(eff["effect_id"], en, cut, inten, enh)
            self.status_bar.showMessage(f"Zaktualizowano {eff['name']}.", 3500)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd Virtual Bass", str(exc))

    def _toggle_effect(self, eff: dict[str, Any], enabled: bool) -> None:
        try:
            eff["state"] = self.device.write_param_u16(eff["effect_id"], 0, 1 if enabled else 0)
            self.status_bar.showMessage(f"{eff['name']}: {'ON' if enabled else 'OFF'}", 3000)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd efektu", str(exc))

    # -----------------------------------------------------------------------
    # Backup / Restore / Save Flash
    # -----------------------------------------------------------------------
    def _backup_json(self) -> None:
        if not self.full_state:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz backup DSP", "arylic_dsp_backup.json", "JSON (*.json)")
        if not path:
            return
        data = self.device.read_all()
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        self.status_bar.showMessage(f"Zapisano backup do {path}", 4000)

    def _restore_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Przywróć backup DSP", "", "JSON (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            effects = data.get("effects", [])
            ans = QMessageBox.question(self, "Przywróć backup", f"Przywrócić {len(effects)} bloków DSP do RAM z pliku {Path(path).name}?")
            if ans != QMessageBox.StandardButton.Yes:
                return
            restored = 0
            for item in effects:
                eid = int(item["effect_id"])
                etype = int(item["effect_type"])
                st = item.get("state", {})
                if etype == proto.TYPE_EQ:
                    self.device.write_eq(eid, proto.EqState.from_dict(st))
                    restored += 1
                elif etype == proto.TYPE_GAIN:
                    self.device.write_gain(eid, st.get("enabled", False), st.get("mute", False), st.get("gain_db", 0.0))
                    restored += 1
                elif etype == proto.TYPE_DELAY:
                    self.device.write_delay(eid, st.get("enabled", False), st.get("delay_l_ms", 0), st.get("delay_r_ms", 0), st.get("hq", True))
                    restored += 1
                elif etype == proto.TYPE_VIRTUAL_BASS:
                    self.device.write_virtual_bass(eid, st.get("enabled", False), st.get("cutoff_hz", 50), st.get("intensity", 30), st.get("enhanced", False))
                    restored += 1
                elif etype in proto.USER_EFFECT_TYPES:
                    pmap = {int(p["selector"]): (int(p["value"]) if p["type"] != "bool" else (1 if p["value"] else 0)) for p in st.get("params", [])}
                    self.device.write_user_effect(eid, st.get("enabled", True), pmap)
                    restored += 1
            self._load_state()
            self.status_bar.showMessage(f"Przywrócono {restored} bloków DSP.", 5000)
        except Exception as exc:
            QMessageBox.critical(self, "Błąd przywracania", str(exc))

    def _save_flash(self) -> None:
        ans = QMessageBox.question(
            self,
            "Zapisz do pamięci Flash",
            "Zapisać aktualne ustawienia DSP i trybów I/O na stałe do pamięci Flash wzmacniacza?",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self.device.save_to_flash()
            self.status_bar.showMessage("Zapisano na stałe do pamięci Flash!", 5000)
            QMessageBox.information(self, "Zapisano", "Ustawienia zostały zapisane w pamięci Flash wzmacniacza.")
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu do Flash", str(exc))

    def closeEvent(self, event: Any) -> None:
        self.device.close()
        super().closeEvent(event)


def run_gui() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(DARK_QSS)
    win = MainWindow()
    win.show()
    return app.exec()
