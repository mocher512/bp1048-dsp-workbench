"""BP1048 DSP Workbench — Shared Apple-inspired Flet UI (Windows, Linux, Android)."""

from __future__ import annotations

import asyncio
import copy
import json
import math
from pathlib import Path
from typing import Any, Callable

import flet as ft

from .. import apo
from .. import optimizer as eq_opt
from .. import presets as preset_mgr
from .. import protocol as proto
from .. import remote_mic as rmic
from .. import room_correction as rc
from ..hid_transport import ArylicDspDevice
from . import theme as T
from .eq_canvas import PeqCanvasChart
from .room_chart import RoomMeasurementChart

FILTER_CODES = ["PK", "LS", "HS", "LP", "HP", "BP", "NH"]
FILTER_LABELS = {
    "PK": "Peaking (PK)",
    "LS": "Low Shelf (LS)",
    "HS": "High Shelf (HS)",
    "LP": "Low Pass (LP)",
    "HP": "High Pass (HP)",
    "BP": "Band Pass (BP)",
    "NH": "Notch (NH)",
}


SQRT2 = math.sqrt(2.0)


def _q_to_oct(q_dsp: float) -> float:
    """Convert BP1048 RBJ Q factor to bandwidth in octaves."""
    q_safe = max(0.05, float(q_dsp))
    return (2.0 / math.log(2.0)) * math.asinh(1.0 / (2.0 * q_safe))


def _dsp_q_to_ff(q_dsp: float, ftype: str) -> float:
    """Convert BP1048 RBJ Q -> FabFilter Pro-Q scale (PK: 1.0 = 1 oct, LS/HS: 1.0 = flat Butterworth)."""
    ft_u = str(ftype).upper()
    if ft_u in ("LS", "HS"):
        return round(max(0.05, float(q_dsp)) * SQRT2, 3)
    if ft_u in ("LP", "HP"):
        return round(max(0.05, float(q_dsp)), 3)
    return round(max(0.05, float(q_dsp)) / SQRT2, 3)


def _ff_q_to_dsp(q_ff: float, ftype: str) -> float:
    """Convert FabFilter Pro-Q scale -> BP1048 RBJ Q for hardware DSP & biquad math."""
    ft_u = str(ftype).upper()
    if ft_u in ("LS", "HS"):
        return round(max(0.05, min(30.0, float(q_ff) / SQRT2)), 4)
    if ft_u in ("LP", "HP"):
        return round(max(0.05, min(30.0, float(q_ff))), 4)
    return round(max(0.05, min(30.0, float(q_ff) * SQRT2)), 4)


def _pm_control(
    value: float | int,
    *,
    is_float: bool,
    min_val: float,
    max_val: float,
    step: float,
    decimals: int = 2,
    suffix: str = "",
    width: int = 62,
    on_change: Callable[[float | int], None],
    disabled: bool = False,
) -> tuple[ft.Row, Callable[[float | int], None]]:
    """Compact [+][value][-] control with left=+ and right=-."""
    state = {"val": float(value) if is_float else int(value)}

    def fmt(v: float | int) -> str:
        return f"{float(v):.{decimals}f}{suffix}" if is_float else f"{int(round(v))}{suffix}"

    txt = ft.TextField(
        value=fmt(state["val"]),
        width=width,
        height=30,
        text_size=12,
        text_align=ft.TextAlign.CENTER,
        content_padding=ft.Padding.symmetric(horizontal=4, vertical=2),
        bgcolor=T.BG_ELEVATED,
        border_color=T.BORDER_SUBTLE,
        focused_border_color=T.ACCENT_BLUE,
        border_radius=8,
        disabled=disabled,
    )

    def commit(new_val: float | int) -> None:
        clamped = max(min_val, min(max_val, float(new_val)))
        state["val"] = round(clamped, decimals) if is_float else int(round(clamped))
        txt.value = fmt(state["val"])
        try:
            txt.update()
        except Exception:
            pass
        on_change(state["val"])

    def on_submit(_e: Any) -> None:
        raw = (txt.value or "").replace(suffix, "").replace(",", ".").strip()
        try:
            commit(float(raw) if is_float else int(round(float(raw))))
        except ValueError:
            txt.value = fmt(state["val"])
            txt.update()

    def on_typing(_e: Any) -> None:
        raw = (txt.value or "").replace(suffix, "").replace(",", ".").strip()
        if not raw or raw in ("-", "+", ".", "-.", "+."):
            return
        try:
            parsed = float(raw)
            if min_val <= parsed <= max_val:
                state["val"] = round(parsed, decimals) if is_float else int(round(parsed))
                on_change(state["val"])
        except ValueError:
            pass

    txt.on_change = on_typing
    txt.on_submit = on_submit
    txt.on_blur = on_submit

    def make_btn(label: str, delta: float) -> ft.Container:
        return ft.Container(
            content=ft.Text(label, size=14, weight=ft.FontWeight.W_700, color=T.TEXT_MUTED if disabled else T.TEXT_PRIMARY),
            width=26,
            height=28,
            alignment=ft.Alignment.CENTER,
            bgcolor=T.BG_ELEVATED,
            border=ft.Border.all(1, T.BORDER_SUBTLE),
            border_radius=7,
            ink=not disabled,
            on_click=(None if disabled else (lambda _e, d=delta: commit(state["val"] + d))),
        )

    row = ft.Row(
        controls=[make_btn("+", step), txt, make_btn("-", -step)],
        spacing=3,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        tight=True,
    )

    def set_external(v: float | int) -> None:
        state["val"] = round(float(v), decimals) if is_float else int(round(v))
        txt.value = fmt(state["val"])

    return row, set_external


class Bp1048FletApp:
    def __init__(self, page: ft.Page) -> None:
        self.page = page
        self.device = ArylicDspDevice()
        self.full_state: dict[str, Any] | None = None
        self.selected_eq_id: int | None = None
        self.eq_draft: dict[str, Any] | None = None
        self.active_tab: int = 0
        self.show_main_sum: bool = True
        self.show_lr_result_view: bool = False
        self._dsp_synced: bool = True
        self._dsp_sync_label: str = "Zgodny z DSP"
        self._show_tone_panel: bool = False
        self._tone_bass_db: float = 0.0
        self._tone_bass_hz: int = 100
        self._tone_treble_db: float = 0.0
        self._tone_treble_hz: int = 8000
        self._xover_hz: int = 80
        self._xover_sub_gain_db: float = 0.0
        self._xover_sub_boost_db: float = 0.0
        self._eq_preset_additive: bool = True
        self._eq_base_backups: dict[int, dict[str, Any]] = {}
        self._rc_last_cal_res: Any = None
        self._gain_tasks: dict[int, asyncio.Task[Any]] = {}
        self._filter_setters: dict[int, tuple[Callable[[Any], None], Callable[[Any], None]]] = {}
        self._rc_before_l_list: list[rc.SweepMeasurement] = []
        self._rc_before_r_list: list[rc.SweepMeasurement] = []
        self._rc_after_l_list: list[rc.SweepMeasurement] = []
        self._rc_after_r_list: list[rc.SweepMeasurement] = []
        self._rc_echo_hint: str = ""
        self._rc_last_corr_l: Any = None
        self._rc_last_corr_r: Any = None
        self._rc_last_pre_l: float = 0.0
        self._rc_last_pre_r: float = 0.0
        self._rc_iteration: int = 0
        self._rc_level_check_msg: str = ""
        self._rc_mic_cal: tuple[Any, Any] | None = None
        self._rc_mic_cal_name: str = ""
        self._rc_method: str = "mmm"  # "mmm" (pink noise figure-8) or "sweep" (log sweep)
        self._rc_use_remote_mic: bool = False
        self.remote_mic = rmic.RemoteMicServer(port=8766)
        self._wiz_step: int = 1
        self._rc_measuring: bool = False
        self._rc_prog_val: float = 0.0
        self._rc_prog_lbl: str = ""
        self._rc_in_dev: int | None = None
        self._rc_out_dev: int | None = None
        self._rc_target_mode: str = "flat"
        self._rc_status_text: str = "Uruchom Kreator powyżej — poprowadzi Cię krok po kroku (na PC, Androidzie i ekranie iPhone'a 16)."

        self._setup_page()
        self._build_shell()
        self.page.run_task(self._async_load_state)

    def _setup_page(self) -> None:
        self.page.title = "ArcDSP — Auto Room Correction & DSP"
        self.page.theme_mode = ft.ThemeMode.DARK
        import sys as _sys
        base_dir = Path(getattr(_sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        icon_p = base_dir / "assets" / "icon.png"
        if icon_p.exists():
            try:
                self.page.window.icon = str(icon_p)
            except Exception:
                pass
        self.page.bgcolor = T.BG_CANVAS
        self.page.padding = 0
        self.page.window.width = 1360
        self.page.window.height = 840
        self.page.on_resize = self._on_resize

    def _is_mobile(self) -> bool:
        w = self.page.width or 1280
        return w < 960

    def _toast(self, msg: str, color: str = T.ACCENT_GREEN) -> None:
        sb = ft.SnackBar(
            content=ft.Text(msg, color=T.TEXT_PRIMARY, size=13),
            bgcolor=T.BG_ELEVATED,
            duration=3200,
        )
        self.page.show_dialog(sb)

    # -----------------------------------------------------------------------
    # Main Shell (Apple-style translucent topbar + responsive nav)
    # -----------------------------------------------------------------------
    def _build_shell(self) -> None:
        self.conn_dot = ft.Container(width=10, height=10, border_radius=999, bgcolor=T.ACCENT_AMBER)
        self.lbl_device = ft.Text("Łączenie z urządzeniem USB HID...", size=12, color=T.TEXT_SECONDARY)

        self.dd_user_preset = ft.Dropdown(
            width=210,
            dense=True,
            text_size=12,
            content_padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            border_radius=10,
            hint_text="Preset DSP",
            on_select=lambda _e: self.page.run_task(self._async_load_preset),
        )

        self.nav_pills_row = ft.Row(spacing=6, tight=True)
        self._rebuild_nav_pills()

        self.topbar_host = ft.Container(
            bgcolor=T.BG_SURFACE,
            border=ft.Border.only(bottom=ft.BorderSide(1, T.BORDER_SUBTLE)),
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        )
        self._rebuild_topbar()

        self.body_host = ft.Container(expand=True, padding=ft.Padding.symmetric(horizontal=10, vertical=8))

        self.mobile_nav = ft.NavigationBar(
            visible=self._is_mobile(),
            bgcolor=T.BG_SURFACE,
            indicator_color="#330A84FF",
            selected_index=0,
            on_change=self._on_mobile_nav_change,
            destinations=[
                ft.NavigationBarDestination(icon=ft.Icons.EQUALIZER_ROUNDED, label="EQ"),
                ft.NavigationBarDestination(icon=ft.Icons.MIC_ROUNDED, label="Pomiar"),
                ft.NavigationBarDestination(icon=ft.Icons.SETTINGS_INPUT_COMPONENT_ROUNDED, label="SPDIF"),
                ft.NavigationBarDestination(icon=ft.Icons.TUNE_ROUNDED, label="Efekty"),
                ft.NavigationBarDestination(icon=ft.Icons.USB_ROUNDED, label="USB"),
            ],
        )

        self.page.navigation_bar = self.mobile_nav
        self.page.add(
            ft.SafeArea(
                expand=True,
                content=ft.Column(controls=[self.topbar_host, self.body_host], expand=True, spacing=0),
            )
        )

    def _rebuild_topbar(self) -> None:
        if self._is_mobile():
            self.dd_user_preset.width = 190
            self.topbar_host.content = ft.Column(
                spacing=6,
                tight=True,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(
                                spacing=8,
                                tight=True,
                                expand=True,
                                controls=[
                                    self.conn_dot,
                                    ft.Column(
                                        spacing=0,
                                        tight=True,
                                        expand=True,
                                        controls=[
                                            ft.Text("ArcDSP", size=15, weight=ft.FontWeight.W_700, color=T.TEXT_PRIMARY),
                                            self.lbl_device,
                                        ],
                                    ),
                                ],
                            ),
                            ft.Row(
                                spacing=4,
                                tight=True,
                                controls=[
                                    ft.OutlinedButton(
                                        "Pobierz z DSP",
                                        icon=ft.Icons.DOWNLOAD_ROUNDED,
                                        on_click=lambda _: self.page.run_task(self._async_load_state),
                                    ),
                                    ft.IconButton(ft.Icons.CHECK_CIRCLE_ROUNDED, icon_size=22, icon_color=T.ACCENT_GREEN, tooltip="Zastosuj EQ (RAM)", on_click=lambda _: self.page.run_task(self._async_apply_eq)),
                                    ft.IconButton(ft.Icons.SAVE_ROUNDED, icon_size=22, icon_color=T.ACCENT_AMBER, tooltip="Zapisz Flash", on_click=lambda _: self._confirm_save_flash()),
                                ],
                            ),
                        ],
                    ),
                    ft.Row(
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            self.dd_user_preset,
                            ft.Button("Wczytaj", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.run_task(self._async_load_preset)),
                            ft.IconButton(ft.Icons.BOOKMARK_ADD_OUTLINED, icon_size=20, tooltip="Zapisz preset", on_click=lambda _: self._open_save_preset_dialog()),
                        ],
                    ),
                ],
            )
        else:
            self.dd_user_preset.width = 210
            self.topbar_host.content = ft.Row(
                wrap=True,
                spacing=12,
                run_spacing=8,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Row(
                        spacing=10,
                        tight=True,
                        controls=[
                            self.conn_dot,
                            ft.Column(
                                spacing=1,
                                tight=True,
                                controls=[
                                    ft.Text("ArcDSP", size=17, weight=ft.FontWeight.W_700, color=T.TEXT_PRIMARY),
                                    self.lbl_device,
                                ],
                            ),
                        ],
                    ),
                    self.nav_pills_row,
                    ft.Row(
                        spacing=6,
                        tight=True,
                        wrap=True,
                        controls=[
                            self.dd_user_preset,
                            ft.Button("Wczytaj", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.run_task(self._async_load_preset)),
                            ft.OutlinedButton("Zapisz", on_click=lambda _: self._open_save_preset_dialog()),
                            ft.OutlinedButton("Pobierz z DSP", icon=ft.Icons.DOWNLOAD_ROUNDED, on_click=lambda _: self.page.run_task(self._async_load_state)),
                            ft.Button("Zastosuj EQ (RAM)", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda _: self.page.run_task(self._async_apply_eq)),
                            ft.Button("Zapisz Flash", bgcolor=T.ACCENT_AMBER, color="#111318", on_click=lambda _: self._confirm_save_flash()),
                        ],
                    ),
                ],
            )

    def _rebuild_nav_pills(self) -> None:
        tabs = [
            (0, "Filtry EQ & Gainy"),
            (1, "Pomiar (Room EQ)"),
            (2, "SPDIF & I/O"),
            (3, "Delay & Efekty"),
            (4, "Diagnostyka USB"),
        ]
        self.nav_pills_row.visible = not self._is_mobile()
        self.nav_pills_row.controls = [
            ft.Container(
                content=ft.Text(
                    title,
                    size=12,
                    weight=ft.FontWeight.W_600,
                    color=T.TEXT_PRIMARY if self.active_tab == idx else T.TEXT_SECONDARY,
                ),
                padding=ft.Padding.symmetric(horizontal=14, vertical=7),
                border_radius=T.RADIUS_PILL,
                bgcolor=T.ACCENT_BLUE if self.active_tab == idx else T.BG_ELEVATED,
                animate=T.ANIM_FAST,
                ink=True,
                on_click=lambda _e, i=idx: self._switch_tab(i),
            )
            for idx, title in tabs
        ]

    def _switch_tab(self, idx: int) -> None:
        self.active_tab = idx
        self.mobile_nav.selected_index = idx
        self._rebuild_nav_pills()
        self._render_active_tab()
        self.page.update()

    def _on_mobile_nav_change(self, e: Any) -> None:
        self._switch_tab(int(e.control.selected_index))

    def _compute_chart_size(self) -> tuple[float, float]:
        mobile = self._is_mobile()
        page_w = float(self.page.width or 1320)
        page_h = float(self.page.height or 820)
        if mobile:
            return max(300.0, page_w - 44.0), 260.0
        chart_w = max(400.0, page_w - 735.0)
        overhead = 450.0 if self._show_tone_panel else 275.0
        chart_h = max(320.0, min(640.0, page_h - overhead))
        return chart_w, chart_h

    def _compute_room_chart_size(self) -> tuple[float, float]:
        mobile = self._is_mobile()
        page_w = float(self.page.width or 1320)
        page_h = float(self.page.height or 820)
        if mobile:
            return max(300.0, page_w - 52.0), 240.0
        chart_w = max(520.0, page_w - 76.0)
        chart_h = max(300.0, min(620.0, page_h * 0.48))
        return chart_w, chart_h

    def _on_resize(self, _e: Any) -> None:
        was_mobile = self.mobile_nav.visible
        now_mobile = self._is_mobile()
        self.mobile_nav.visible = now_mobile
        self._rebuild_nav_pills()
        if was_mobile != now_mobile:
            self._rebuild_topbar()
            self._render_active_tab()
        elif self.active_tab == 0 and hasattr(self, "peq_chart") and self.full_state:
            cw, ch = self._compute_chart_size()
            self.peq_chart.resize(cw, ch)
        elif self.active_tab == 1 and hasattr(self, "room_chart"):
            rw, rh = self._compute_room_chart_size()
            self.room_chart.resize(rw, rh)
        self.page.update()

    # -----------------------------------------------------------------------
    # Device Data Loading (off UI thread!)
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

    async def _async_load_state(self) -> None:
        self.conn_dot.bgcolor = T.ACCENT_AMBER
        try:
            self.conn_dot.update()
        except Exception:
            pass
        try:
            def _read() -> dict[str, Any]:
                if not self.device.connected:
                    self.device.open()
                return self.device.read_all()

            self.full_state = await asyncio.to_thread(_read)
            d = self.full_state["device"]
            self.conn_dot.bgcolor = T.ACCENT_GREEN
            self.lbl_device.value = (
                f"{d['manufacturer']} {d['product']} (0x{d['vendor_id']:04X}:0x{d['product_id']:04X} • {d['transport']}) • {len(self.full_state['effects'])} bloków"
            )
            eqs = self._effects_by_type(proto.TYPE_EQ)
            if self.selected_eq_id is None or not any(e["effect_id"] == self.selected_eq_id for e in eqs):
                left = next((e for e in eqs if "left" in e["name"].lower()), None)
                self.selected_eq_id = (left or eqs[0])["effect_id"] if eqs else None
            self.eq_draft = None
            self._refresh_presets_dropdown()
            self._render_active_tab()
            self.page.update()
        except Exception as exc:
            self.conn_dot.bgcolor = T.ACCENT_RED
            self.lbl_device.value = f"Rozłączono: {exc}"
            self._refresh_presets_dropdown()
            self._render_active_tab()
            self._toast(f"Błąd USB: {exc}", T.ACCENT_RED)
            self.page.update()

    def _refresh_presets_dropdown(self) -> None:
        items = preset_mgr.list_user_presets()
        self.dd_user_preset.options = [ft.DropdownOption(key=it["path"], text=it["name"]) for it in items]
        if items and not self.dd_user_preset.value:
            self.dd_user_preset.value = items[0]["path"]

    def _render_active_tab(self) -> None:
        if self.active_tab == 0:
            self.body_host.content = self._build_tab_eq_and_gains()
        elif self.active_tab == 1:
            self.body_host.content = self._build_tab_room_correction()
        elif self.active_tab == 2:
            self.body_host.content = self._build_tab_io()
        elif self.active_tab == 3:
            self.body_host.content = self._build_tab_fx()
        else:
            self.body_host.content = self._build_tab_diagnostics()

    # -----------------------------------------------------------------------
    # TAB 0: Compact Gains (top) + Tall PEQ Chart (left) + Compact 10-band Table (right)
    # -----------------------------------------------------------------------
    def _build_tab_eq_and_gains(self) -> ft.Control:
        if not self.full_state:
            return ft.Container(
                alignment=ft.Alignment.CENTER,
                expand=True,
                content=ft.Column(
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=12,
                    controls=[
                        ft.Icon(ft.Icons.USB_OFF_ROUNDED, size=48, color=T.TEXT_MUTED),
                        ft.Text("Brak połączenia z układem BP1048 / Arylic", size=16, weight=ft.FontWeight.W_600),
                        ft.Text("Podłącz wzmacniacz kablem USB (lub USB-C OTG na Androidzie) i kliknij Pobierz z DSP — albo użyj trybu pomiaru i eksportu APO bez Arylica.", color=T.TEXT_SECONDARY, size=13),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.CENTER,
                            wrap=True,
                            spacing=10,
                            controls=[
                                ft.Button("Pobierz z DSP (Połącz)", icon=ft.Icons.DOWNLOAD_ROUNDED, bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.run_task(self._async_load_state)),
                                ft.OutlinedButton("Przejdź do Pomiaru (bez Arylica / APO / Auto)", icon=ft.Icons.MIC_ROUNDED, on_click=lambda _: self._switch_tab(1)),
                            ],
                        ),
                    ],
                ),
            )

        # 1. Compact Gains bar ABOVE EQ channel selector
        gains = self._effects_by_type(proto.TYPE_GAIN)
        gain_tiles: list[ft.Control] = []
        for g in gains:
            st = g["state"]
            eid = g["effect_id"]
            short = g["name"].replace("Source Pregain - ", "Src: ")
            chk = ft.Checkbox(label=short, value=bool(st["enabled"]), label_style=ft.TextStyle(size=12, weight=ft.FontWeight.W_600))
            pm_row, _ = _pm_control(
                float(st["gain_db"]),
                is_float=True,
                min_val=-30.0,
                max_val=12.0,
                step=0.1,
                decimals=1,
                suffix=" dB",
                width=72,
                on_change=lambda v, eff=g, e_id=eid, c=chk: self._schedule_gain_write(eff, e_id, bool(c.value), float(v)),
            )
            chk.on_change = lambda _e, eff=g, e_id=eid, c=chk, s=st: self._schedule_gain_write(eff, e_id, bool(c.value), float(eff["state"]["gain_db"]))
            gain_tiles.append(
                ft.Container(
                    bgcolor=T.BG_ELEVATED,
                    border=ft.Border.all(1, T.BORDER_SUBTLE),
                    border_radius=10,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    content=ft.Row(controls=[chk, pm_row], spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                )
            )
        gains_bar = T.card(
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(controls=gain_tiles, wrap=True, spacing=8, run_spacing=6),
        )

        # 2. EQ Channel selector + APO / Optimizer buttons
        eqs = self._effects_by_type(proto.TYPE_EQ)
        ch_pills = []
        for e in eqs:
            eid = e["effect_id"]
            active = eid == self.selected_eq_id
            ch_pills.append(
                ft.Container(
                    content=ft.Text(
                        f"{e['name']} ({e['state']['active_count']}/10)",
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=T.TEXT_PRIMARY if active else T.TEXT_SECONDARY,
                    ),
                    padding=ft.Padding.symmetric(horizontal=12, vertical=7),
                    border_radius=T.RADIUS_PILL,
                    bgcolor=T.ACCENT_BLUE if active else T.BG_ELEVATED,
                    border=ft.Border.all(1, T.ACCENT_BLUE if active else T.BORDER_SUBTLE),
                    ink=True,
                    on_click=lambda _e, target=eid: self._select_eq_channel(target),
                )
            )

        dd_builtin = ft.Dropdown(
            width=175,
            dense=True,
            text_size=12,
            hint_text="Dodaj styl EQ...",
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            border_radius=10,
            options=[ft.DropdownOption(key=k, text=k) for k in preset_mgr.BUILTIN_EQ_PRESETS],
            on_select=lambda e: self.page.run_task(self._async_apply_builtin_eq_preset, e.control.value),
        )
        chk_add_preset = ft.Checkbox(
            label="Dodaj do EQ (nie nadpisuj)",
            label_style=ft.TextStyle(size=11),
            value=self._eq_preset_additive,
            on_change=lambda e: setattr(self, "_eq_preset_additive", bool(e.control.value)),
        )
        has_base_bak = self.selected_eq_id in self._eq_base_backups

        channel_bar = ft.Row(
            wrap=True,
            spacing=6,
            run_spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                *ch_pills,
                ft.Container(width=8),
                ft.Button(
                    "Barwa & Sub 2.1" + (" ▲" if self._show_tone_panel else " ▼"),
                    bgcolor=T.ACCENT_PURPLE if self._show_tone_panel else T.BG_ELEVATED,
                    color=T.TEXT_PRIMARY,
                    on_click=lambda _: self._toggle_tone_panel(),
                ),
                dd_builtin,
                chk_add_preset,
                *(
                    [ft.OutlinedButton("Cofnij styl", on_click=lambda _: self._restore_eq_base_backup())]
                    if has_base_bak
                    else []
                ),
                ft.Button("Import APO", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self._open_apo_import_dialog()),
                ft.Button("Rozłóż >10 (Main+L+R)", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda _: self._open_smart_split_dialog()),
                ft.OutlinedButton("Eksport L+R+Gainy", on_click=lambda _: self._export_combined_apo_dialog()),
            ],
        )

        # Ensure draft for active channel
        current = self._find_effect(self.selected_eq_id)
        if current and (self.eq_draft is None or self.eq_draft.get("_eid") != self.selected_eq_id):
            self.eq_draft = copy.deepcopy(current["state"])
            self.eq_draft["_eid"] = self.selected_eq_id

        # 3. Chart (LEFT) — single compact control row above chart + bounded chart size
        mobile = self._is_mobile()
        chart_w, chart_h = self._compute_chart_size()

        self._filter_setters.clear()
        self.peq_chart = PeqCanvasChart(
            width=chart_w,
            height=chart_h,
            on_filter_drag=self._on_chart_filter_drag,
        )
        self._update_chart_data()

        chk_eq_en = ft.Checkbox(
            label="EQ aktywny",
            label_style=ft.TextStyle(size=12, weight=ft.FontWeight.W_600),
            value=bool(self.eq_draft["enabled"]) if self.eq_draft else False,
            on_change=lambda e: self._set_eq_header("enabled", bool(e.control.value)),
        )
        pm_pregain, _ = _pm_control(
            float(self.eq_draft["pre_gain_db"]) if self.eq_draft else 0.0,
            is_float=True,
            min_val=-24.0,
            max_val=12.0,
            step=0.01,
            decimals=2,
            suffix=" dB",
            width=64,
            on_change=lambda v: self._set_eq_header("pre_gain_db", float(v)),
        )
        chk_sum = ft.Checkbox(
            label="Suma z Main",
            label_style=ft.TextStyle(size=12),
            value=self.show_main_sum,
            on_change=lambda e: self._toggle_show_sum(bool(e.control.value)),
        )
        btn_lr_view = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
            border_radius=T.RADIUS_PILL,
            bgcolor=T.ACCENT_BLUE if self.show_lr_result_view else T.BG_ELEVATED,
            border=ft.Border.all(1, T.ACCENT_BLUE if self.show_lr_result_view else T.BORDER_SUBTLE),
            ink=True,
            on_click=lambda _: self._toggle_lr_result_view(),
            content=ft.Text(
                "Wynikowy L + R",
                size=12,
                weight=ft.FontWeight.W_600,
                color=T.TEXT_PRIMARY if self.show_lr_result_view else T.TEXT_SECONDARY,
            ),
        )
        self.chk_dsp_synced = ft.Checkbox(
            label=self._dsp_sync_label,
            label_style=ft.TextStyle(
                size=11,
                weight=ft.FontWeight.W_600,
                color=T.ACCENT_GREEN if self._dsp_synced else T.ACCENT_AMBER,
            ),
            value=self._dsp_synced,
            disabled=True,
        )

        chart_card = T.card(
            padding=10,
            expand=not mobile,
            content=ft.Column(
                spacing=8,
                tight=True,
                controls=[
                    ft.Row(
                        wrap=True,
                        spacing=8,
                        run_spacing=6,
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(
                                spacing=6,
                                tight=True,
                                wrap=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[chk_eq_en, ft.Text("PreGain:", size=12, color=T.TEXT_SECONDARY), pm_pregain, chk_sum, btn_lr_view, self.chk_dsp_synced],
                            ),
                            ft.Row(
                                spacing=6,
                                tight=True,
                                controls=[
                                    ft.OutlinedButton("Kopiuj L↔R", on_click=lambda _: self.page.run_task(self._async_copy_lr)),
                                    ft.OutlinedButton("Wyzeruj", on_click=lambda _: self._reset_eq()),
                                ],
                            ),
                        ],
                    ),
                    self.peq_chart.control,
                ],
            ),
        )

        # 4. Compact 10-band Filter Table (Desktop inline / Mobile clean tappable rows opening edit modal)
        filter_rows: list[ft.Control] = []
        if self.eq_draft:
            for idx, flt in enumerate(self.eq_draft["filters"][:10]):
                if mobile:
                    c_en = ft.Checkbox(
                        value=bool(flt["enabled"]),
                        on_change=lambda e, r=idx: self._on_filter_edit(r, "enabled", bool(e.control.value)),
                    )
                    no_gain = flt["type"] in ("LP", "HP", "BP", "NH")
                    gain_txt = "—" if no_gain else f"{float(flt['gain_db']):+.2f} dB"
                    type_lbl = FILTER_LABELS.get(flt["type"], flt["type"])
                    q_dsp = float(flt["q"])
                    q_ff = _dsp_q_to_ff(q_dsp, flt["type"])
                    summary = f"{type_lbl}  •  {int(flt['freq_hz'])} Hz  •  Q {q_ff:.3f} ({_q_to_oct(q_dsp):.2f} oct)  •  {gain_txt}"
                    filter_rows.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                            bgcolor=T.BG_ELEVATED if flt["enabled"] else T.BG_SURFACE,
                            border=ft.Border.all(1, T.BORDER_SUBTLE),
                            border_radius=10,
                            ink=True,
                            on_click=lambda _e, r=idx: self._open_edit_filter_dialog(r),
                            content=ft.Row(
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    c_en,
                                    ft.Text(f"F{idx+1}", width=24, size=12, weight=ft.FontWeight.W_700, color=T.ACCENT_BLUE),
                                    ft.Text(
                                        summary,
                                        size=12,
                                        color=T.TEXT_PRIMARY if flt["enabled"] else T.TEXT_MUTED,
                                        expand=True,
                                    ),
                                    ft.Icon(ft.Icons.EDIT_ROUNDED, size=18, color=T.TEXT_SECONDARY),
                                ],
                            ),
                        )
                    )
                    continue

                no_gain = flt["type"] in ("LP", "HP", "BP", "NH")
                c_en = ft.Checkbox(
                    value=bool(flt["enabled"]),
                    on_change=lambda e, r=idx: self._on_filter_edit(r, "enabled", bool(e.control.value)),
                )
                dd_type = ft.Dropdown(
                    value=flt["type"],
                    width=142,
                    dense=True,
                    text_size=11,
                    content_padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                    bgcolor=T.BG_ELEVATED,
                    border_color=T.BORDER_SUBTLE,
                    border_radius=8,
                    options=[ft.DropdownOption(key=c, text=FILTER_LABELS[c]) for c in FILTER_CODES],
                    on_select=lambda e, r=idx: self._on_filter_type_edit(r, str(e.control.value)),
                )
                pm_freq, set_freq = _pm_control(
                    int(flt["freq_hz"]),
                    is_float=False,
                    min_val=10,
                    max_val=24000,
                    step=1,
                    suffix=" Hz",
                    width=74,
                    on_change=lambda v, r=idx: self._on_filter_edit(r, "freq_hz", int(v)),
                )
                q_dsp_init = float(flt["q"])
                q_ff_init = _dsp_q_to_ff(q_dsp_init, flt["type"])
                lbl_oct = ft.Text(
                    f"{_q_to_oct(q_dsp_init):.2f} oct",
                    width=48,
                    size=10,
                    color=T.TEXT_SECONDARY,
                    text_align=ft.TextAlign.CENTER,
                )

                def _on_q_change(v: float | int, r: int = idx, lo: ft.Text = lbl_oct, ft_code: str = flt["type"]) -> None:
                    q_dsp_new = _ff_q_to_dsp(float(v), ft_code)
                    lo.value = f"{_q_to_oct(q_dsp_new):.2f} oct"
                    try:
                        lo.update()
                    except Exception:
                        pass
                    self._on_filter_edit(r, "q", q_dsp_new)

                pm_q, _ = _pm_control(
                    q_ff_init,
                    is_float=True,
                    min_val=0.05,
                    max_val=25.0,
                    step=0.05,
                    decimals=3,
                    width=56,
                    on_change=_on_q_change,
                )
                pm_gain, set_gain = _pm_control(
                    float(flt["gain_db"]),
                    is_float=True,
                    min_val=-24.0,
                    max_val=24.0,
                    step=0.01,
                    decimals=2,
                    suffix=" dB",
                    width=74,
                    disabled=no_gain,
                    on_change=lambda v, r=idx: self._on_filter_edit(r, "gain_db", float(v)),
                )
                self._filter_setters[idx] = (set_freq, set_gain)

                filter_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=4, vertical=2),
                        border=ft.Border.only(bottom=ft.BorderSide(1, "#1D212D")),
                        content=ft.Row(
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text(f"F{idx+1}", width=22, size=11, weight=ft.FontWeight.W_700, color=T.ACCENT_BLUE),
                                c_en,
                                dd_type,
                                pm_freq,
                                pm_q,
                                lbl_oct,
                                pm_gain,
                            ],
                        ),
                    )
                )

        active_cnt = sum(1 for f in (self.eq_draft["filters"] if self.eq_draft else []) if f.get("enabled"))
        filters_card = T.card(
            padding=10,
            content=ft.Column(
                spacing=6,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text(f"Filtry EQ ({active_cnt}/10)", size=13, weight=ft.FontWeight.W_700),
                            ft.Button(
                                "+ Dodaj filtr (upchnij w 10)",
                                bgcolor=T.ACCENT_BLUE,
                                color=T.TEXT_PRIMARY,
                                on_click=lambda _: self._open_add_filter_dialog(),
                            ),
                        ],
                    ),
                    ft.Column(controls=filter_rows, spacing=2, scroll=ft.ScrollMode.AUTO),
                ],
            ),
        )
        if not mobile:
            filters_card.width = 678

        main_area = (
            ft.Column(controls=[chart_card, filters_card], spacing=10)
            if mobile
            else ft.Row(controls=[chart_card, filters_card], spacing=10, vertical_alignment=ft.CrossAxisAlignment.START)
        )

        tone_panel = self._build_tone_and_xover_panel() if self._show_tone_panel else None

        return ft.Column(
            controls=[gains_bar, channel_bar, *([tone_panel] if tone_panel else []), main_area],
            spacing=8,
            expand=True,
            scroll=ft.ScrollMode.AUTO,
        )

    def _toggle_tone_panel(self) -> None:
        self._show_tone_panel = not self._show_tone_panel
        self._render_active_tab()
        self.page.update()

    def _build_tone_and_xover_panel(self) -> ft.Control:
        """Compact Tone (Bass/Treble shelves with cutoff freq) + 2.1 Subwoofer Crossover (HP L/R + LP Mono)."""
        lbl_bass = ft.Text(f"Bas: {self._tone_bass_db:+.1f} dB", size=12, weight=ft.FontWeight.W_600, width=92)
        sl_bass = ft.Slider(
            min=-12.0,
            max=12.0,
            divisions=48,
            value=self._tone_bass_db,
            width=180,
            active_color=T.ACCENT_BLUE,
            on_change=lambda e: (setattr(self, "_tone_bass_db", round(float(e.control.value), 1)), setattr(lbl_bass, "value", f"Bas: {self._tone_bass_db:+.1f} dB"), lbl_bass.update()),
        )
        pm_bass_hz, _ = _pm_control(
            self._tone_bass_hz,
            is_float=False,
            min_val=35,
            max_val=350,
            step=5,
            suffix=" Hz",
            width=66,
            on_change=lambda v: setattr(self, "_tone_bass_hz", int(v)),
        )

        lbl_treb = ft.Text(f"Wysokie: {self._tone_treble_db:+.1f} dB", size=12, weight=ft.FontWeight.W_600, width=108)
        sl_treb = ft.Slider(
            min=-12.0,
            max=12.0,
            divisions=48,
            value=self._tone_treble_db,
            width=180,
            active_color=T.ACCENT_PURPLE,
            on_change=lambda e: (setattr(self, "_tone_treble_db", round(float(e.control.value), 1)), setattr(lbl_treb, "value", f"Wysokie: {self._tone_treble_db:+.1f} dB"), lbl_treb.update()),
        )
        pm_treb_hz, _ = _pm_control(
            self._tone_treble_hz,
            is_float=False,
            min_val=1500,
            max_val=15000,
            step=250,
            suffix=" Hz",
            width=72,
            on_change=lambda v: setattr(self, "_tone_treble_hz", int(v)),
        )

        pm_xover_hz, _ = _pm_control(
            self._xover_hz,
            is_float=False,
            min_val=40,
            max_val=250,
            step=5,
            suffix=" Hz",
            width=66,
            on_change=lambda v: setattr(self, "_xover_hz", int(v)),
        )
        pm_sub_gain, _ = _pm_control(
            self._xover_sub_gain_db,
            is_float=True,
            min_val=-12.0,
            max_val=12.0,
            step=0.5,
            decimals=1,
            suffix=" dB",
            width=66,
            on_change=lambda v: setattr(self, "_xover_sub_gain_db", float(v)),
        )
        pm_sub_boost, _ = _pm_control(
            self._xover_sub_boost_db,
            is_float=True,
            min_val=0.0,
            max_val=12.0,
            step=0.5,
            decimals=1,
            suffix=" dB",
            width=66,
            on_change=lambda v: setattr(self, "_xover_sub_boost_db", float(v)),
        )

        return T.card(
            padding=12,
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("Barwa bieżącego kanału (Bas / Wysokie — dodaje się do obecnego EQ, bez nadpisywania)", size=13, weight=ft.FontWeight.W_700),
                    ft.Row(
                        wrap=True,
                        spacing=10,
                        run_spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[lbl_bass, sl_bass, ft.Text("do:", size=11, color=T.TEXT_SECONDARY), pm_bass_hz]),
                            ft.Row(spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[lbl_treb, sl_treb, ft.Text("od:", size=11, color=T.TEXT_SECONDARY), pm_treb_hz]),
                            ft.OutlinedButton("Harman (+3 / -1.5)", on_click=lambda _: self._load_harman_into_tone_panel()),
                            ft.Button("Nałóż barwę (RAM)", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.run_task(self._async_apply_tone_shelves)),
                            ft.OutlinedButton("Zeruj barwę", on_click=lambda _: self._reset_tone_shelves()),
                        ],
                    ),
                    ft.Divider(height=1, color=T.BORDER_SUBTLE),
                    ft.Text("Zwrotnica 2.1 — Subwoofer (Mono): odcina bas z kolumn L/R (HP) i puszcza go tylko na Mono (LP + podbicie)", size=13, weight=ft.FontWeight.W_700),
                    ft.Text(
                        "Uwaga: filtr HP zakładany jest na Left EQ i Right EQ (nie na Main EQ), aby pełny bas dalej docierał do kanału Mono (subwoofera).",
                        size=11,
                        color=T.TEXT_SECONDARY,
                    ),
                    ft.Row(
                        wrap=True,
                        spacing=12,
                        run_spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[ft.Text("Podział (Crossover):", size=12, color=T.TEXT_SECONDARY), pm_xover_hz]),
                            ft.Row(spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[ft.Text("Poziom Sub (Mono):", size=12, color=T.TEXT_SECONDARY), pm_sub_gain]),
                            ft.Row(spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[ft.Text("Podbicie Sub (LS):", size=12, color=T.TEXT_SECONDARY), pm_sub_boost]),
                            ft.Button("Zastosuj zwrotnicę 2.1 (RAM)", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda _: self.page.run_task(self._async_apply_sub_crossover)),
                            ft.OutlinedButton("Usuń HP/LP", on_click=lambda _: self.page.run_task(self._async_remove_sub_crossover)),
                        ],
                    ),
                ],
            ),
        )

    def _load_harman_into_tone_panel(self) -> None:
        self._tone_bass_db = 3.0
        self._tone_bass_hz = 105
        self._tone_treble_db = -1.5
        self._tone_treble_hz = 6000
        self._show_tone_panel = True
        self._render_active_tab()
        self.page.update()

    async def _async_apply_tone_shelves(self) -> None:
        if self.selected_eq_id is None or not self.eq_draft:
            return
        eid = self.selected_eq_id
        if eid not in self._eq_base_backups:
            self._eq_base_backups[eid] = copy.deepcopy(self.eq_draft)
        base = copy.deepcopy(self._eq_base_backups[eid])
        base_active = [proto.EqFilter.from_dict(f) for f in base.get("filters", []) if f.get("enabled")]

        extra: list[proto.EqFilter] = []
        if abs(self._tone_bass_db) >= 0.1:
            extra.append(proto.EqFilter(True, "LS", self._tone_bass_hz, 0.707, self._tone_bass_db))
        if abs(self._tone_treble_db) >= 0.1:
            extra.append(proto.EqFilter(True, "HS", self._tone_treble_hz, 0.707, self._tone_treble_db))

        combined = base_active + extra
        base_pre = float(base.get("pre_gain_db", 0.0))

        if len(combined) <= 10:
            padded = [f.to_dict() for f in combined]
            while len(padded) < 10:
                padded.append({"enabled": False, "type": "PK", "freq_hz": 1000, "q": 0.707, "gain_db": 0.0})
            self.eq_draft = {"enabled": True, "pre_gain_db": base_pre, "filters": padded, "_eid": eid}
            if self.device.connected:
                await self._async_apply_eq()
                self._toast(f"✓ OK — Nałożono barwę (Bas {self._tone_bass_db:+.1f} dB @ {self._tone_bass_hz} Hz, Wys {self._tone_treble_db:+.1f} dB @ {self._tone_treble_hz} Hz) do RAM!")
                return
            self._render_active_tab()
            self._toast(f"Nałożono barwę (Bas {self._tone_bass_db:+.1f} dB @ {self._tone_bass_hz} Hz, Wys {self._tone_treble_db:+.1f} dB @ {self._tone_treble_hz} Hz).")
            self.page.update()
            return

        self._toast("Łączenie barwy z istniejącymi filtrami (upchnięcie w 10 pasmach)...", T.ACCENT_AMBER)

        def _fit() -> dict[str, Any]:
            freqs = eq_opt.DEFAULT_FREQS
            target = eq_opt.eval_filter_list_db(combined, 0.0, freqs)
            st, _ = eq_opt.fit_peq_bank(target, freqs, max_bands=10, stop_tol_db=0.05)
            st.pre_gain_db = base_pre
            return st.to_dict()

        merged = await asyncio.to_thread(_fit)
        merged["_eid"] = eid
        self.eq_draft = merged
        if self.device.connected:
            await self._async_apply_eq()
            self._toast("✓ OK — Nałożono barwę na obecne EQ i wysłano do RAM Arylica!")
            return
        self._render_active_tab()
        self._toast("Nałożono barwę na obecne EQ!")
        self.page.update()

    def _reset_tone_shelves(self) -> None:
        self._tone_bass_db = 0.0
        self._tone_treble_db = 0.0
        self._restore_eq_base_backup()

    async def _async_apply_sub_crossover(self) -> None:
        """Apply 2.1 active crossover: HP on Left+Right (keeping calibration!), LP + gain/boost on Mono."""
        if not self.full_state:
            return
        eqs = self._effects_by_type(proto.TYPE_EQ)
        l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
        r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
        m_eff = next((e for e in eqs if "mono" in e["name"].lower()), None)
        if not (l_eff and r_eff and m_eff):
            self._toast("Nie znaleziono bloków Left / Right / Mono EQ w tym urządzeniu.", T.ACCENT_RED)
            return

        xover = int(self._xover_hz)
        sub_gain = float(self._xover_sub_gain_db)
        sub_boost = float(self._xover_sub_boost_db)
        self._toast(f"Ustawianie zwrotnicy 2.1 @ {xover} Hz (HP na L+R, LP na Mono)...", T.ACCENT_AMBER)

        def _apply() -> None:
            hp_flt = proto.EqFilter(True, "HP", xover, 0.707, 0.0)
            for eff in (l_eff, r_eff):
                st_d = copy.deepcopy(eff["state"])
                # Remove any previous HP crossover filter so repeated applies stay clean
                flts = [proto.EqFilter.from_dict(f) for f in st_d.get("filters", []) if f.get("enabled") and f.get("type") != "HP"]
                if len(flts) >= 10:
                    # Refit existing PEQ filters into 9 bands so slot 10 holds the exact HP crossover!
                    freqs = eq_opt.DEFAULT_FREQS
                    target = eq_opt.eval_filter_list_db(flts, 0.0, freqs)
                    fitted_9, _ = eq_opt.fit_peq_bank(target, freqs, max_bands=9, stop_tol_db=0.05)
                    flts = [f for f in fitted_9.filters if f.enabled]
                flts.append(hp_flt)
                while len(flts) < 10:
                    flts.append(proto.EqFilter(False, "PK", 1000, 0.707, 0.0))
                new_st = proto.EqState(enabled=True, pre_gain_db=float(st_d.get("pre_gain_db", 0.0)), filters=flts[:10])
                eff["state"] = self.device.write_eq(eff["effect_id"], new_st)

            # Mono (subwoofer): LP @ xover + optional LS bass boost + PreGain level
            mono_flts: list[proto.EqFilter] = [proto.EqFilter(True, "LP", xover, 0.707, 0.0)]
            if sub_boost >= 0.1:
                mono_flts.append(proto.EqFilter(True, "LS", max(40, int(xover * 0.75)), 0.707, sub_boost))
            while len(mono_flts) < 10:
                mono_flts.append(proto.EqFilter(False, "PK", 1000, 0.707, 0.0))
            mono_st = proto.EqState(enabled=True, pre_gain_db=sub_gain, filters=mono_flts)
            m_eff["state"] = self.device.write_eq(m_eff["effect_id"], mono_st)

        try:
            await asyncio.to_thread(_apply)
            self.eq_draft = None
            self._render_active_tab()
            self._toast(f"Zwrotnica 2.1 aktywna @ {xover} Hz! Bas odcięty na L+R (HP) i skierowany na Mono (LP, {sub_gain:+.1f} dB).")
            self.page.update()
        except Exception as exc:
            self._toast(f"Błąd zwrotnicy 2.1: {exc}", T.ACCENT_RED)

    async def _async_remove_sub_crossover(self) -> None:
        if not self.full_state:
            return
        eqs = self._effects_by_type(proto.TYPE_EQ)
        l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
        r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
        m_eff = next((e for e in eqs if "mono" in e["name"].lower()), None)

        def _clear() -> None:
            for eff in (l_eff, r_eff):
                if not eff:
                    continue
                st_d = copy.deepcopy(eff["state"])
                for f in st_d.get("filters", []):
                    if f.get("type") == "HP":
                        f["enabled"] = False
                eff["state"] = self.device.write_eq(eff["effect_id"], proto.EqState.from_dict(st_d))
            if m_eff:
                st_d = copy.deepcopy(m_eff["state"])
                for f in st_d.get("filters", []):
                    if f.get("type") == "LP":
                        f["enabled"] = False
                m_eff["state"] = self.device.write_eq(m_eff["effect_id"], proto.EqState.from_dict(st_d))

        try:
            await asyncio.to_thread(_clear)
            self.eq_draft = None
            self._render_active_tab()
            self._toast("Usunięto filtry zwrotnicy HP (L/R) i LP (Mono).")
            self.page.update()
        except Exception as exc:
            self._toast(f"Błąd usuwania zwrotnicy: {exc}", T.ACCENT_RED)

    def _select_eq_channel(self, eid: int) -> None:
        self.selected_eq_id = eid
        self.eq_draft = None
        self._render_active_tab()
        self.page.update()

    def _set_eq_header(self, key: str, val: Any) -> None:
        if not self.eq_draft:
            return
        self.eq_draft[key] = val
        self._update_chart_data()

    def _set_dsp_sync_state(self, synced: bool, label: str) -> None:
        self._dsp_synced = synced
        self._dsp_sync_label = label
        if hasattr(self, "chk_dsp_synced"):
            self.chk_dsp_synced.value = synced
            self.chk_dsp_synced.label = label
            self.chk_dsp_synced.label_style = ft.TextStyle(
                size=11,
                weight=ft.FontWeight.W_600,
                color=T.ACCENT_GREEN if synced else T.ACCENT_AMBER,
            )
            try:
                self.chk_dsp_synced.update()
            except Exception:
                pass

    def _toggle_show_sum(self, val: bool) -> None:
        self.show_main_sum = val
        self._update_chart_data()

    def _toggle_lr_result_view(self) -> None:
        self.show_lr_result_view = not self.show_lr_result_view
        self._render_active_tab()
        self.page.update()

    def _on_filter_edit(self, row: int, key: str, val: Any) -> None:
        if not self.eq_draft:
            return
        self.eq_draft["filters"][row][key] = val
        self._set_dsp_sync_state(False, "Edycja (kliknij Zastosuj)")
        self._update_chart_data()

    def _on_filter_type_edit(self, row: int, ftype: str) -> None:
        if not self.eq_draft:
            return
        self.eq_draft["filters"][row]["type"] = ftype
        self._set_dsp_sync_state(False, "Edycja (kliknij Zastosuj)")
        self._render_active_tab()
        self.page.update()

    def _on_chart_filter_drag(self, idx: int, new_freq: int, new_gain: float) -> None:
        setters = self._filter_setters.get(idx)
        self._set_dsp_sync_state(False, "Edycja (kliknij Zastosuj)")
        if setters:
            set_f, set_g = setters
            set_f(new_freq)
            set_g(new_gain)
            try:
                self.page.update()
            except Exception:
                pass

    def _update_chart_data(self) -> None:
        if not hasattr(self, "peq_chart") or not self.eq_draft:
            return
        overlays: list[tuple[str, str, bool, list[dict[str, Any]]]] = []
        if self.full_state:
            eqs = self._effects_by_type(proto.TYPE_EQ)
            current = self._find_effect(self.selected_eq_id)
            main_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
            l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
            r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
            mono_eff = next((e for e in eqs if "mono" in e["name"].lower()), None)

            def _eff_state(eff: dict[str, Any] | None) -> dict[str, Any] | None:
                if not eff:
                    return None
                return self.eq_draft if eff["effect_id"] == self.selected_eq_id else eff["state"]

            m_st = _eff_state(main_eff)
            l_st = _eff_state(l_eff)
            r_st = _eff_state(r_eff)
            mo_st = _eff_state(mono_eff)

            if self.show_lr_result_view:
                # Dedicated clean result view: Total Left (Blue) + Total Right (Red) + Total Mono if active (Amber)
                if l_st:
                    overlays.append(("Wynikowy LEWY (Main + L)", T.ACCENT_BLUE, False, [s for s in (m_st, l_st) if s]))
                if r_st:
                    overlays.append(("Wynikowy PRAWY (Main + R)", T.ACCENT_RED, False, [s for s in (m_st, r_st) if s]))
                if mo_st and mo_st.get("enabled"):
                    overlays.append(("Wynikowy MONO (Main + Sub)", T.ACCENT_AMBER, False, [s for s in (m_st, mo_st) if s]))
                self.peq_chart.set_data(self.eq_draft, overlays=overlays, summary_only=True)
                return

            if self.show_main_sum and current and main_eff:
                if "main" in current["name"].lower():
                    if l_st:
                        overlays.append(("Main + Left", T.ACCENT_GREEN, False, [m_st, l_st]))
                    if r_st:
                        overlays.append(("Main + Right", T.ACCENT_RED, False, [m_st, r_st]))
                else:
                    overlays.append(("Main EQ", "#94A3B8", False, [m_st]))
                    overlays.append((f"Suma: Main + {current['name']}", T.ACCENT_AMBER, False, [m_st, self.eq_draft]))
        self.peq_chart.set_data(self.eq_draft, overlays=overlays, summary_only=False)

    def _schedule_gain_write(self, eff: dict[str, Any], eid: int, enabled: bool, gain_db: float) -> None:
        eff["state"]["enabled"] = enabled
        eff["state"]["gain_db"] = gain_db
        prev = self._gain_tasks.get(eid)
        if prev and not prev.done():
            prev.cancel()

        async def _debounced() -> None:
            await asyncio.sleep(0.18)
            try:
                updated = await asyncio.to_thread(self.device.write_gain, eid, enabled, False, gain_db)
                eff["state"] = updated
            except Exception as exc:
                self._toast(f"Błąd zapisu Gain: {exc}", T.ACCENT_RED)

        self._gain_tasks[eid] = self.page.run_task(_debounced)

    async def _async_apply_eq(self) -> None:
        if not self.eq_draft or self.selected_eq_id is None:
            return
        try:
            eq_obj = proto.EqState.from_dict(self.eq_draft)
            updated = await asyncio.to_thread(self.device.write_eq, self.selected_eq_id, eq_obj)
            eff = self._find_effect(self.selected_eq_id)
            if eff:
                eff["state"] = updated
            self.eq_draft = copy.deepcopy(updated)
            self.eq_draft["_eid"] = self.selected_eq_id
            self._set_dsp_sync_state(True, "Zgodny z DSP")
            self._render_active_tab()
            self._toast(f"✓ OK — Zastosowano {eff['name'] if eff else 'EQ'} w DSP (RAM).")
            self.page.update()
        except Exception as exc:
            self._toast(f"Błąd zapisu EQ: {exc}", T.ACCENT_RED)

    def _reset_eq(self) -> None:
        if not self.eq_draft:
            return
        self.eq_draft["pre_gain_db"] = 0.0
        self.eq_draft["filters"] = [{"enabled": False, "type": "PK", "freq_hz": 1000, "q": 0.707, "gain_db": 0.0} for _ in range(10)]
        self._render_active_tab()
        self._toast("Wyzerowano tabelę EQ (kliknij Zastosuj, aby wysłać).")
        self.page.update()

    async def _async_copy_lr(self) -> None:
        eqs = self._effects_by_type(proto.TYPE_EQ)
        left = next((e for e in eqs if "left" in e["name"].lower()), None)
        right = next((e for e in eqs if "right" in e["name"].lower()), None)
        if not left or not right or not self.eq_draft:
            return
        target = right if self.selected_eq_id == left["effect_id"] else left
        try:
            updated = await asyncio.to_thread(self.device.write_eq, target["effect_id"], proto.EqState.from_dict(self.eq_draft))
            target["state"] = updated
            self._render_active_tab()
            self._toast(f"Skopiowano filtry do {target['name']}.")
            self.page.update()
        except Exception as exc:
            self._toast(f"Błąd kopiowania: {exc}", T.ACCENT_RED)

    async def _async_apply_builtin_eq_preset(self, pname: str | None) -> None:
        if not pname or self.selected_eq_id is None:
            return
        preset_eq = preset_mgr.BUILTIN_EQ_PRESETS.get(pname)
        if not preset_eq:
            return

        # If Harman In-Room is chosen, populate and open the Barwa panel so user can tweak Gain & Hz live!
        if "harman" in pname.lower():
            self._tone_bass_db = 3.0
            self._tone_bass_hz = 105
            self._tone_treble_db = -1.5
            self._tone_treble_hz = 6000
            self._show_tone_panel = True

        if not self._eq_preset_additive or not self.eq_draft:
            self.eq_draft = copy.deepcopy(preset_eq)
            self.eq_draft["_eid"] = self.selected_eq_id
            if self.device.connected:
                await self._async_apply_eq()
                self._toast(f"✓ OK — Wgrano styl '{pname}' do RAM Arylica!", T.ACCENT_GREEN)
                return
            self._render_active_tab()
            self._toast(f"Załadowano styl '{pname}' (tryb offline).")
            self.page.update()
            return

        # Additive mode: preserve base EQ so style presets layer ON TOP without overwriting calibration!
        eid = self.selected_eq_id
        if eid not in self._eq_base_backups:
            self._eq_base_backups[eid] = copy.deepcopy(self.eq_draft)
        base = copy.deepcopy(self._eq_base_backups[eid])

        base_active = [proto.EqFilter.from_dict(f) for f in base.get("filters", []) if f.get("enabled")]
        style_active = [proto.EqFilter.from_dict(f) for f in preset_eq.get("filters", []) if f.get("enabled")]
        combined = base_active + style_active
        new_pre = round(float(base.get("pre_gain_db", 0.0)) + float(preset_eq.get("pre_gain_db", 0.0)), 2)

        if len(combined) <= 10:
            padded = [f.to_dict() for f in combined]
            while len(padded) < 10:
                padded.append({"enabled": False, "type": "PK", "freq_hz": 1000, "q": 0.707, "gain_db": 0.0})
            self.eq_draft = {"enabled": True, "pre_gain_db": new_pre, "filters": padded, "_eid": eid}
            if self.device.connected:
                await self._async_apply_eq()
                self._toast(f"✓ OK — Dodano styl '{pname}' ({len(combined)}/10 filtrów) i wysłano do RAM Arylica!", T.ACCENT_GREEN)
                return
            self._render_active_tab()
            self._toast(f"Dodano styl '{pname}' do obecnego EQ ({len(combined)}/10 filtrów).")
            self.page.update()
            return

        # >10 filters total: refit combined response cleanly into 10 optimal PEQ bands
        self._toast(f"Łączenie obecnego EQ + '{pname}' ({len(combined)} filtrów → 10 pasm)...", T.ACCENT_AMBER)

        def _merge_fit() -> tuple[dict[str, Any], float]:
            freqs = eq_opt.DEFAULT_FREQS
            target = eq_opt.eval_filter_list_db(combined, 0.0, freqs)
            st, curve = eq_opt.fit_peq_bank(target, freqs, max_bands=10, stop_tol_db=0.05)
            st.pre_gain_db = new_pre
            rmse = float(((curve - target) ** 2).mean() ** 0.5)
            return st.to_dict(), rmse

        merged_dict, rmse = await asyncio.to_thread(_merge_fit)
        merged_dict["_eid"] = eid
        self.eq_draft = merged_dict
        if self.device.connected:
            await self._async_apply_eq()
            self._toast(f"✓ OK — Dodano styl '{pname}' (RMSE={rmse:.2f} dB) i wysłano do RAM Arylica!", T.ACCENT_GREEN)
            return
        self._render_active_tab()
        self._toast(f"Dodano styl '{pname}' na wierzch obecnego EQ (dopasowanie RMSE={rmse:.2f} dB).")
        self.page.update()

    def _restore_eq_base_backup(self) -> None:
        if self.selected_eq_id is None or self.selected_eq_id not in self._eq_base_backups:
            return
        self.eq_draft = copy.deepcopy(self._eq_base_backups.pop(self.selected_eq_id))
        self.eq_draft["_eid"] = self.selected_eq_id
        self._render_active_tab()
        self._toast("Przywrócono bazowe EQ sprzed dodania stylu.")
        self.page.update()

    def _open_edit_filter_dialog(self, idx: int) -> None:
        if not self.eq_draft:
            return
        flt = self.eq_draft["filters"][idx]
        cur = dict(flt)

        chk_en = ft.Checkbox(label="Filtr aktywny (ON)", value=bool(cur["enabled"]), on_change=lambda e: cur.__setitem__("enabled", bool(e.control.value)))
        dd_t = ft.Dropdown(
            value=cur["type"],
            width=190,
            dense=True,
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            options=[ft.DropdownOption(key=c, text=FILTER_LABELS[c]) for c in FILTER_CODES],
            on_select=lambda e: cur.__setitem__("type", str(e.control.value)),
        )
        q_dsp_cur = float(cur["q"])
        q_ff_cur = _dsp_q_to_ff(q_dsp_cur, cur["type"])
        lbl_oct_dlg = ft.Text(f"({_q_to_oct(q_dsp_cur):.2f} oct • FF Q)", size=12, color=T.TEXT_SECONDARY)

        def _on_q_dlg(v: float | int) -> None:
            q_dsp_new = _ff_q_to_dsp(float(v), cur["type"])
            cur["q"] = q_dsp_new
            lbl_oct_dlg.value = f"({_q_to_oct(q_dsp_new):.2f} oct • FF Q)"
            try:
                lbl_oct_dlg.update()
            except Exception:
                pass

        pm_f, _ = _pm_control(int(cur["freq_hz"]), is_float=False, min_val=10, max_val=24000, step=1, suffix=" Hz", width=86, on_change=lambda v: cur.__setitem__("freq_hz", int(v)))
        pm_q, _ = _pm_control(q_ff_cur, is_float=True, min_val=0.05, max_val=25.0, step=0.05, decimals=3, width=86, on_change=_on_q_dlg)
        pm_g, _ = _pm_control(float(cur["gain_db"]), is_float=True, min_val=-24.0, max_val=24.0, step=0.01, decimals=2, suffix=" dB", width=86, on_change=lambda v: cur.__setitem__("gain_db", float(v)))

        def _save(_e: Any) -> None:
            self.eq_draft["filters"][idx] = cur
            self.page.pop_dialog()
            self._render_active_tab()
            self.page.update()

        dlg = ft.AlertDialog(
            title=ft.Text(f"Edycja filtra F{idx + 1}"),
            content=ft.Column(
                tight=True,
                spacing=10,
                controls=[
                    chk_en,
                    ft.Row(controls=[ft.Text("Typ:", width=90, color=T.TEXT_SECONDARY), dd_t]),
                    ft.Row(controls=[ft.Text("Częstotl.:", width=90, color=T.TEXT_SECONDARY), pm_f]),
                    ft.Row(controls=[ft.Text("Q / Oktawy:", width=90, color=T.TEXT_SECONDARY), pm_q, lbl_oct_dlg], spacing=6),
                    ft.Row(controls=[ft.Text("Gain:", width=90, color=T.TEXT_SECONDARY), pm_g]),
                ],
            ),
            actions=[
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.Button("Zapisz filtr", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=_save),
            ],
        )
        self.page.show_dialog(dlg)

    # -----------------------------------------------------------------------
    # TAB 1: Room Correction (MMM "ósemki" + Sweep + Wireless iPhone 16 Mic + 30-band Car EQ)
    # -----------------------------------------------------------------------
    def _build_tab_room_correction(self) -> ft.Control:
        devs = rc.list_audio_devices()
        inputs = devs.get("inputs", [])
        outputs = devs.get("outputs", [])
        err_msg = devs.get("error")

        if outputs and self._rc_out_dev is None:
            # Prefer MME/DirectSound Arylic USB output (avoids silent WASAPI/WDM-KS mismatches)
            arylic_out = next(
                (o for o in outputs if ("up2stream" in o["name"].lower() or "arylic" in o["name"].lower()) and "mme" in o.get("api", "").lower()),
                None,
            ) or next(
                (o for o in outputs if "up2stream" in o["name"].lower() or "arylic" in o["name"].lower()),
                None,
            )
            self._rc_out_dev = (arylic_out or outputs[0])["id"]
        if inputs and self._rc_in_dev is None:
            out_api = next((o.get("api", "") for o in outputs if o["id"] == self._rc_out_dev), "")
            same_api_in = next((i for i in inputs if out_api and i.get("api", "") == out_api), None)
            self._rc_in_dev = (same_api_in or inputs[0])["id"]

        mobile = self._is_mobile()
        dd_w = max(260, int((self.page.width or 380) - 56)) if mobile else None
        dd_in = ft.Dropdown(
            label="Wejście audio (lokalny mikrofon / interfejs)",
            value=str(self._rc_in_dev) if self._rc_in_dev is not None else None,
            dense=True,
            expand=not mobile,
            width=dd_w,
            disabled=self._rc_use_remote_mic,
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            options=[ft.DropdownOption(key=str(d["id"]), text=d["name"]) for d in inputs],
            on_select=lambda e: setattr(self, "_rc_in_dev", int(e.control.value)),
        )
        dd_out = ft.Dropdown(
            label="Wyjście audio (Arylic USB / Bluetooth / AUX)",
            value=str(self._rc_out_dev) if self._rc_out_dev is not None else None,
            dense=True,
            expand=not mobile,
            width=dd_w,
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            options=[ft.DropdownOption(key=str(d["id"]), text=d["name"]) for d in outputs],
            on_select=lambda e: setattr(self, "_rc_out_dev", int(e.control.value)),
        )
        audio_dev_picker = (
            ft.Column(controls=[dd_in, dd_out], spacing=8)
            if mobile
            else ft.Row(controls=[dd_in, dd_out], spacing=8)
        )

        dd_method = ft.Dropdown(
            label="Metoda pomiaru",
            value=self._rc_method,
            dense=True,
            width=295 if not mobile else dd_w,
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            options=[
                ft.DropdownOption(key="mmm", text="Kręcenie ósemek — MMM (różowy szum 12 s)"),
                ft.DropdownOption(key="sweep", text="Klasyczny Sweep (4 s + odległość L/R)"),
            ],
            on_select=lambda e: self._set_rc_method(str(e.control.value)),
        )
        dd_target = ft.Dropdown(
            label="Krzywa docelowa",
            value=self._rc_target_mode,
            dense=True,
            width=245 if not mobile else dd_w,
            bgcolor=T.BG_ELEVATED,
            border_color=T.BORDER_SUBTLE,
            options=[
                ft.DropdownOption(key="flat", text="Liniowa (Flat 0 dB)"),
                ft.DropdownOption(key="harman", text="Harman (+2.5 dB bas, -1.5 dB góra)"),
                ft.DropdownOption(key="warm", text="Ciepła (+3 dB bas, -3 dB góra)"),
            ],
            on_select=lambda e: setattr(self, "_rc_target_mode", str(e.control.value)),
        )

        chk_iphone = ft.Switch(
            label="Bezprzewodowy mikrofon iPhone 16 (Wi-Fi / Safari)",
            value=self._rc_use_remote_mic,
            on_change=lambda e: self._toggle_remote_mic(bool(e.control.value)),
        )

        remote_banner: list[ft.Control] = []
        if self._rc_use_remote_mic:
            conn_ok = self.remote_mic.client_connected
            url_str = self.remote_mic.url
            remote_banner.append(
                ft.Container(
                    bgcolor="#102B1C" if conn_ok else "#251E10",
                    border=ft.Border.all(1, T.ACCENT_GREEN if conn_ok else T.ACCENT_AMBER),
                    border_radius=10,
                    padding=10,
                    content=ft.Column(
                        spacing=4,
                        controls=[
                            ft.Row(
                                wrap=True,
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Text(
                                        f"iPhone 16: {'POŁĄCZONO ✓' if conn_ok else 'Oczekiwanie na Safari...'}",
                                        size=13,
                                        weight=ft.FontWeight.W_700,
                                        color=T.ACCENT_GREEN if conn_ok else T.ACCENT_AMBER,
                                    ),
                                    ft.Text(url_str, size=13, weight=ft.FontWeight.W_600, selectable=True, color=T.ACCENT_BLUE),
                                    ft.OutlinedButton(
                                        "Sprawdź połączenie",
                                        on_click=lambda _: (self._render_active_tab(), self.page.update()),
                                    ),
                                ],
                            ),
                            ft.Text(
                                "Otwórz ten adres w Safari na iPhonie 16 (w tej samej sieci Wi-Fi lub na hotspocie z telefonu). "
                                "Przy pierwszym wejściu kliknij 'Pokaż szczegóły → przejdź do tej witryny', a potem 'Połącz mikrofon iPhone 16'.",
                                size=11,
                                color=T.TEXT_SECONDARY,
                            ),
                        ],
                    ),
                )
            )

        before_l = rc.average_measurements(self._rc_before_l_list) if self._rc_before_l_list else None
        before_r = rc.average_measurements(self._rc_before_r_list) if self._rc_before_r_list else None
        after_l = rc.average_measurements(self._rc_after_l_list) if self._rc_after_l_list else None
        after_r = rc.average_measurements(self._rc_after_r_list) if self._rc_after_r_list else None
        cal_ok = self._rc_mic_cal is not None
        cal_lbl = f"Kalibracja mikr. ({self._rc_mic_cal_name or 'własna'}) ✓" if cal_ok else "Kalibracja mikr. (.cal / iPhone 16)"

        # Before vs After comparison chart (scales dynamically with window / fullscreen)
        rc_w, rc_h = self._compute_room_chart_size()
        self.room_chart = RoomMeasurementChart(width=rc_w, height=rc_h)
        self.room_chart.render(
            eq_opt.DEFAULT_FREQS,
            before_l=before_l.curve_db if before_l else None,
            before_r=before_r.curve_db if before_r else None,
            after_l=after_l.curve_db if after_l else None,
            after_r=after_r.curve_db if after_r else None,
        )
        room_chart = self.room_chart

        # Metrics summary card (Before vs After + Stereo + Distance)
        metrics_controls: list[ft.Control] = []
        if before_l and before_r:
            m_before = rc.compute_room_metrics(before_l, before_r, self._rc_target_mode)
            dist = m_before["dist_diff_cm"]
            if math.isnan(dist):
                dist_hint = "Odległość L/R: tryb MMM nie mierzy czasu (przełącz na Sweep, jeśli chcesz sprawdzić cm/ms)"
            elif abs(dist) < 1.5:
                dist_hint = f"Odległość L/R: idealnie równa ({dist:+.1f} cm)"
            elif dist > 0:
                dist_hint = f"Prawa kolumna jest bliżej o ~{abs(dist):.1f} cm ({abs(m_before['time_diff_ms']):.2f} ms) — odsuń lekko prawą dla idealnej fazy"
            else:
                dist_hint = f"Lewa kolumna jest bliżej o ~{abs(dist):.1f} cm ({abs(m_before['time_diff_ms']):.2f} ms) — odsuń lekko lewą dla idealnej fazy"

            if after_l and after_r:
                m_after = rc.compute_room_metrics(after_l, after_r, self._rc_target_mode)
                metrics_controls.append(
                    ft.Text(
                        f"PRZED → PO korekcji (iteracja {self._rc_iteration}, weryfikacja z L:{len(self._rc_after_l_list)} / R:{len(self._rc_after_r_list)} pkt):\n"
                        f"• Odchyłka od celu (RMSE):  Lewy {m_before['rmse_l_db']} dB → {m_after['rmse_l_db']} dB  |  Prawy {m_before['rmse_r_db']} dB → {m_after['rmse_r_db']} dB\n"
                        f"• Zgodność stereofonii (L–R):  {m_before['stereo_match_rmse_db']} dB → {m_after['stereo_match_rmse_db']} dB\n"
                        f"• Balans głośności L vs R:  {m_before['level_balance_lr_db']:+.2f} dB → {m_after['level_balance_lr_db']:+.2f} dB\n"
                        f"• {dist_hint}",
                        size=12,
                        color=T.ACCENT_GREEN,
                    )
                )
            else:
                metrics_controls.append(
                    ft.Text(
                        f"Pomiar PRZED korekcją (L: {len(self._rc_before_l_list)} pkt, R: {len(self._rc_before_r_list)} pkt):\n"
                        f"• Odchyłka od celu (RMSE):  Lewy {m_before['rmse_l_db']} dB (max {m_before['max_dev_l_db']} dB)  |  Prawy {m_before['rmse_r_db']} dB (max {m_before['max_dev_r_db']} dB)\n"
                        f"• Zgodność stereofonii (L–R):  {m_before['stereo_match_rmse_db']} dB  |  Balans L vs R: {m_before['level_balance_lr_db']:+.2f} dB\n"
                        f"• {dist_hint}",
                        size=12,
                        color=T.TEXT_PRIMARY,
                    )
                )
            if self._rc_echo_hint:
                metrics_controls.append(ft.Text(self._rc_echo_hint, size=12, color=T.ACCENT_BLUE))

        self.lbl_rc_status = ft.Text(self._rc_status_text, size=12, color=T.TEXT_SECONDARY)
        self.rc_prog_bar = ft.ProgressBar(
            value=self._rc_prog_val,
            visible=self._rc_measuring,
            color=T.ACCENT_GREEN,
            bgcolor=T.BG_ELEVATED,
            height=10,
            border_radius=99,
        )
        self.rc_prog_txt = ft.Text(
            self._rc_prog_lbl,
            size=13,
            weight=ft.FontWeight.W_700,
            color=T.ACCENT_GREEN if self._rc_measuring else T.TEXT_SECONDARY,
            visible=bool(self._rc_prog_lbl),
        )

        # Guided Step-by-Step Wizard Card (synced live with iPhone 16 Safari!)
        wiz_card = self._build_rc_wizard_card(before_l, before_r)

        step1_hint = (
            "Krok 1 — Pomiar PRZED (MMM: podczas 12 s szumu powoli zataczaj mikrofonem ósemki wokół głowy):"
            if self._rc_method == "mmm"
            else "Krok 1 — Pomiar PRZED (Sweep 4 s: możesz kliknąć 2–3 razy wokół głowy, aby uśrednić):"
        )
        step2_hint = (
            "Krok 2 — Weryfikacja PO korekcji (również przez kręcenie ósemek MMM!) i dostrojenie:"
            if self._rc_method == "mmm"
            else "Krok 2 — Weryfikacja PO korekcji (z aktywnym EQ) i iteracyjne dostrojenie:"
        )
        cal_btn_txt = "Kalibruj i wgraj do Arylica" if self.full_state else "Oblicz korekcję (tryb Samochód / offline)"

        controls: list[ft.Control] = [
            wiz_card,
            T.card(
                content=ft.Column(
                    spacing=10,
                    controls=[
                        ft.Text("Ustawienia pomiaru i panel zaawansowany", size=15, weight=ft.FontWeight.W_700),
                        *(
                            [ft.Text(f"⚠ {err_msg}", color=T.ACCENT_AMBER, size=12)]
                            if err_msg
                            else []
                        ),
                        chk_iphone,
                        *remote_banner,
                        audio_dev_picker,
                        ft.Row(
                            wrap=True,
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                dd_method,
                                dd_target,
                                ft.OutlinedButton(cal_lbl, on_click=lambda _: self._open_mic_cal_dialog()),
                                ft.OutlinedButton("Wyczyść pomiary", on_click=lambda _: self._clear_rc_measurements()),
                            ],
                        ),
                        ft.Text(step1_hint, size=12, color=T.TEXT_SECONDARY),
                        ft.Row(
                            wrap=True,
                            spacing=8,
                            controls=[
                                ft.Button(
                                    f"+ Zmierz LEWY przed ({len(self._rc_before_l_list)})",
                                    bgcolor=T.ACCENT_BLUE,
                                    color=T.TEXT_PRIMARY,
                                    disabled=self._rc_measuring,
                                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "L", False),
                                ),
                                ft.Button(
                                    f"+ Zmierz PRAWY przed ({len(self._rc_before_r_list)})",
                                    bgcolor=T.ACCENT_BLUE,
                                    color=T.TEXT_PRIMARY,
                                    disabled=self._rc_measuring,
                                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "R", False),
                                ),
                                ft.Button(
                                    cal_btn_txt,
                                    bgcolor=T.ACCENT_GREEN,
                                    color="#09120B",
                                    disabled=self._rc_measuring or not (before_l and before_r),
                                    on_click=lambda _: self.page.run_task(self._async_calibrate_and_apply, False),
                                ),
                                ft.OutlinedButton(
                                    "Tabela EQ 30 pasm (Samochód)",
                                    disabled=not (before_l and before_r),
                                    on_click=lambda _: self._open_car_30band_eq_dialog(),
                                ),
                                ft.OutlinedButton(
                                    "Eksportuj do APO (.txt)",
                                    disabled=self._rc_last_cal_res is None,
                                    on_click=lambda _: self._open_export_room_apo_dialog(),
                                ),
                            ],
                        ),
                        ft.Text(step2_hint, size=12, color=T.TEXT_SECONDARY),
                        ft.Row(
                            wrap=True,
                            spacing=8,
                            controls=[
                                ft.OutlinedButton(
                                    f"+ Weryfikuj LEWY po ({len(self._rc_after_l_list)})",
                                    disabled=self._rc_measuring,
                                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "L", True),
                                ),
                                ft.OutlinedButton(
                                    f"+ Weryfikuj PRAWY po ({len(self._rc_after_r_list)})",
                                    disabled=self._rc_measuring,
                                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "R", True),
                                ),
                                ft.Button(
                                    "✨ Popraw filtry wg weryfikacji (+1)",
                                    bgcolor=T.ACCENT_PURPLE,
                                    color=T.TEXT_PRIMARY,
                                    disabled=self._rc_measuring or not (after_l and after_r and self._rc_last_corr_l is not None),
                                    on_click=lambda _: self.page.run_task(self._async_calibrate_and_apply, True),
                                ),
                                ft.OutlinedButton(
                                    "Wyczyść serię PO",
                                    disabled=not (self._rc_after_l_list or self._rc_after_r_list),
                                    on_click=lambda _: self._clear_rc_after_only(),
                                ),
                            ],
                        ),
                        room_chart.control,
                        *(
                            [
                                ft.Container(
                                    bgcolor="#122119" if (after_l and after_r) else T.BG_ELEVATED,
                                    border=ft.Border.all(1, T.ACCENT_GREEN if (after_l and after_r) else T.BORDER_SUBTLE),
                                    border_radius=10,
                                    padding=10,
                                    content=ft.Column(controls=metrics_controls, spacing=4),
                                )
                            ]
                            if metrics_controls
                            else []
                        ),
                        ft.Container(
                            bgcolor="#0B0D13",
                            border=ft.Border.all(1, T.BORDER_SUBTLE),
                            border_radius=10,
                            padding=10,
                            content=self.lbl_rc_status,
                        ),
                    ],
                )
            )
        ]
        return ft.Column(controls=controls, spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)

    def _build_rc_wizard_card(self, before_l: Any, before_r: Any) -> ft.Control:
        """Step-by-step guided measurement & verification wizard, synced live to iPhone 16 Safari."""
        step = self._wiz_step
        is_mmm = self._rc_method == "mmm"
        dur_txt = "12 s (kręcenie ósemek MMM)" if is_mmm else "4 s (Sweep)"
        has_arylic = bool(self.full_state and self.device.connected)

        steps_meta = {
            1: (
                "Krok 1 / 5 • Przygotowanie",
                "Przygotuj system i mikrofon",
                "1) Wyłącz efekty 3D / Stereo Widen / Loudness w DSP lub radiu.\n"
                "2) Ustaw normalną głośność słuchania i wycisz muzykę.\n"
                "3) Jeśli używasz iPhone'a 16: włącz przełącznik poniżej i otwórz link w Safari.",
            ),
            2: (
                "Krok 2 / 5 • Pomiar LEWY (PRZED)",
                f"Zmierz kanał LEWY — {dur_txt}",
                "Usiądź na miejscu odsłuchu (fotel kierowcy / kanapa), trzymaj dolny mikrofon na wysokości uszu. "
                + ("Po odliczaniu 3..2..1 powoli zataczaj ósemki (lewo ↔ środek ↔ prawo) wokół głowy przez 12 s!" if is_mmm else "Po odliczaniu 3..2..1 trzymaj mikrofon nieruchomo przez 4 s."),
            ),
            3: (
                "Krok 3 / 5 • Pomiar PRAWY (PRZED)",
                f"Zmierz kanał PRAWY — {dur_txt}",
                "Pozostań w tej samej pozycji odsłuchowej. "
                + ("Po odliczaniu 3..2..1 powoli zataczaj ósemki wokół głowy w tym samym zakresie co dla lewego kanału!" if is_mmm else "Po odliczaniu 3..2..1 trzymaj mikrofon nieruchomo przez 4 s."),
            ),
            4: (
                "Krok 4 / 5 • Wyliczenie i nałożenie korekcji",
                "Kalibracja DSP / Tabela 30 pasm",
                "Kliknij poniżej, aby wyliczyć korekcję. "
                + ("Aplikacja automatycznie wgra filtry Main+Left+Right oraz wyrówna głośność L/R do Arylica." if has_arylic else "Następnie otwórz Tabelę EQ 30 pasm i przepisz wartości dB na suwaki radia samochodowego."),
            ),
            5: (
                "Krok 5 / 5 • Weryfikacja PO korekcji",
                "Sprawdź efekt i dostrój filtry",
                "Zrób pomiar weryfikacyjny LEWY i PRAWY (znów kręcąc ósemki MMM), aby zobaczyć wykres PRZED vs PO oraz poprawę stereofonii. "
                "Jeśli chcesz jeszcze precyzyjniej — kliknij 'Dostrojenie (iteracja +1)'!",
            ),
        }
        badge, title, desc = steps_meta.get(step, steps_meta[1])
        self.remote_mic.set_wizard_state(badge, title, desc.replace("\n", " "))

        action_btns: list[ft.Control] = []
        if step == 1:
            action_btns.append(
                ft.Button(
                    "🔊 Test głośności i mikrofonu (3 s)",
                    bgcolor=T.ACCENT_GREEN,
                    color="#09120B",
                    disabled=self._rc_measuring,
                    on_click=lambda _: self.page.run_task(self._async_level_check),
                )
            )
            action_btns.append(
                ft.Button("Rozpocznij → Krok 2 (LEWY)", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self._set_wiz_step(2))
            )
        elif step == 2:
            action_btns.append(
                ft.Button(
                    "▶ Start pomiaru LEWY (3..2..1)",
                    bgcolor=T.ACCENT_BLUE,
                    color=T.TEXT_PRIMARY,
                    disabled=self._rc_measuring,
                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "L", False, True),
                )
            )
            if before_l:
                action_btns.append(ft.OutlinedButton("Dalej → Krok 3 (PRAWY)", on_click=lambda _: self._set_wiz_step(3)))
        elif step == 3:
            action_btns.append(
                ft.Button(
                    "▶ Start pomiaru PRAWY (3..2..1)",
                    bgcolor=T.ACCENT_BLUE,
                    color=T.TEXT_PRIMARY,
                    disabled=self._rc_measuring,
                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "R", False, True),
                )
            )
            if before_r:
                action_btns.append(ft.OutlinedButton("Dalej → Krok 4 (Kalibracja)", on_click=lambda _: self._set_wiz_step(4)))
        elif step == 4:
            action_btns.append(
                ft.Button(
                    "⚡ Kalibruj i wgraj do Arylica" if has_arylic else "⚡ Wylicz korekcję (Samochód)",
                    bgcolor=T.ACCENT_GREEN,
                    color="#09120B",
                    disabled=self._rc_measuring or not (before_l and before_r),
                    on_click=lambda _: self.page.run_task(self._async_calibrate_and_apply, False, True),
                )
            )
            if before_l and before_r:
                action_btns.append(ft.OutlinedButton("Pokaż tabelę 30 pasm (Samochód)", on_click=lambda _: self._open_car_30band_eq_dialog()))
            if self._rc_last_cal_res is not None:
                action_btns.append(ft.OutlinedButton("Eksportuj do APO (.txt)", on_click=lambda _: self._open_export_room_apo_dialog()))
            if self._rc_iteration > 0:
                action_btns.append(ft.OutlinedButton("Dalej → Krok 5 (Weryfikacja PO)", on_click=lambda _: self._set_wiz_step(5)))
        elif step == 5:
            after_l_ok = bool(self._rc_after_l_list)
            after_r_ok = bool(self._rc_after_r_list)
            action_btns.append(
                ft.Button(
                    f"▶ + Weryfikuj LEWY po ({len(self._rc_after_l_list)})",
                    bgcolor=T.ACCENT_BLUE,
                    color=T.TEXT_PRIMARY,
                    disabled=self._rc_measuring,
                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "L", True, False),
                )
            )
            action_btns.append(
                ft.Button(
                    f"▶ + Weryfikuj PRAWY po ({len(self._rc_after_r_list)})",
                    bgcolor=T.ACCENT_BLUE,
                    color=T.TEXT_PRIMARY,
                    disabled=self._rc_measuring,
                    on_click=lambda _: self.page.run_task(self._async_measure_channel, "R", True, False),
                )
            )
            if after_l_ok and after_r_ok and self._rc_last_corr_l is not None:
                action_btns.append(
                    ft.Button(
                        "✨ Popraw filtry wg weryfikacji (+1)",
                        bgcolor=T.ACCENT_PURPLE,
                        color=T.TEXT_PRIMARY,
                        disabled=self._rc_measuring,
                        on_click=lambda _: self.page.run_task(self._async_calibrate_and_apply, True, False),
                    )
                )
                if not has_arylic:
                    action_btns.append(ft.OutlinedButton("Zaktualizowana tabela 30 pasm", on_click=lambda _: self._open_car_30band_eq_dialog()))
                action_btns.append(ft.OutlinedButton("Eksportuj do APO (.txt)", on_click=lambda _: self._open_export_room_apo_dialog()))

        nav_pills = [
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                border_radius=T.RADIUS_PILL,
                bgcolor=T.ACCENT_BLUE if step == i else T.BG_ELEVATED,
                ink=True,
                on_click=lambda _e, s=i: self._set_wiz_step(s),
                content=ft.Text(f"{i}", size=11, weight=ft.FontWeight.W_700, color=T.TEXT_PRIMARY if step == i else T.TEXT_SECONDARY),
            )
            for i in range(1, 6)
        ]

        return ft.Container(
            bgcolor="#121826",
            border=ft.Border.all(1.5, T.ACCENT_BLUE),
            border_radius=14,
            padding=14,
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        wrap=True,
                        spacing=8,
                        controls=[
                            ft.Text(badge, size=12, weight=ft.FontWeight.W_700, color=T.ACCENT_BLUE),
                            ft.Row(
                                spacing=6,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    *nav_pills,
                                    ft.OutlinedButton(
                                        "↺ Od nowa",
                                        disabled=self._rc_measuring,
                                        on_click=lambda _: self._clear_rc_measurements(reset_wizard=True),
                                    ),
                                ],
                            ),
                        ],
                    ),
                    ft.Text(title, size=17, weight=ft.FontWeight.W_700, color=T.TEXT_PRIMARY),
                    ft.Text(desc, size=12, color=T.TEXT_SECONDARY),
                    *(
                        [
                            ft.Container(
                                bgcolor=T.BG_ELEVATED,
                                border=ft.Border.all(1, T.BORDER_SUBTLE),
                                border_radius=8,
                                padding=8,
                                content=ft.Text(self._rc_level_check_msg, size=12, weight=ft.FontWeight.W_600, color=T.TEXT_PRIMARY),
                            )
                        ]
                        if (step == 1 and self._rc_level_check_msg)
                        else []
                    ),
                    self.rc_prog_txt,
                    self.rc_prog_bar,
                    ft.Row(wrap=True, spacing=8, controls=action_btns),
                ],
            ),
        )

    def _set_wiz_step(self, step: int) -> None:
        self._wiz_step = max(1, min(5, int(step)))
        self._render_active_tab()
        self.page.update()

    def _set_rc_method(self, method: str) -> None:
        self._rc_method = method
        self._render_active_tab()
        self.page.update()

    def _toggle_remote_mic(self, enabled: bool) -> None:
        self._rc_use_remote_mic = enabled
        if enabled:
            try:
                url = self.remote_mic.start()
                if self._rc_mic_cal is None:
                    first_name, first_txt = next(iter(rc.BUILTIN_MIC_CAL_TEXTS.items()))
                    self._rc_mic_cal = rc.parse_mic_cal_text(first_txt)
                    self._rc_mic_cal_name = "iPhone 16"
                self._toast(f"Serwer mikrofonu uruchomiony: {url} (wczytano profil iPhone 16)")
            except Exception as exc:
                self._rc_use_remote_mic = False
                self._toast(f"Błąd serwera mikrofonu: {exc}", T.ACCENT_RED)
        else:
            self.remote_mic.stop()
        self._render_active_tab()
        self.page.update()

    def _clear_rc_after_only(self) -> None:
        self._rc_after_l_list.clear()
        self._rc_after_r_list.clear()
        self._rc_status_text = "Wyczyszczono pomiary weryfikacyjne PO — możesz zmierzyć nową serię wielopunktową."
        self._render_active_tab()
        self.page.update()

    def _clear_rc_measurements(self, reset_wizard: bool = False) -> None:
        self._rc_before_l_list.clear()
        self._rc_before_r_list.clear()
        self._rc_after_l_list.clear()
        self._rc_after_r_list.clear()
        self._rc_echo_hint = ""
        self._rc_last_corr_l = None
        self._rc_last_corr_r = None
        self._rc_last_cal_res = None
        self._rc_last_pre_l = 0.0
        self._rc_last_pre_r = 0.0
        self._rc_iteration = 0
        self._rc_level_check_msg = ""
        self._rc_prog_lbl = ""
        self._rc_prog_val = 0.0
        if reset_wizard:
            self._wiz_step = 1
        self._rc_status_text = "Wyczyszczono pomiary. Kreator gotowy od Kroku 1."
        self._render_active_tab()
        self.page.update()

    async def _async_level_check(self) -> None:
        """Play a 2.5 s pink noise burst on L+R and check microphone RMS/Peak dBFS level."""
        if self._rc_measuring:
            return
        self._rc_measuring = True
        self._rc_prog_lbl = "🔊 Test głośności (2.5 s) — słuchaj szumu z obu kolumn..."
        self._rc_prog_val = 0.5
        self._render_active_tab()
        self.page.update()
        try:
            def _run() -> dict[str, Any]:
                if self._rc_use_remote_mic:
                    pink = rc.generate_pink_noise(duration_s=2.5)
                    stereo = rc.build_stereo_signal(pink, channel="LR", tail_s=0.2)
                    rec = self.remote_mic.record_with_playback(
                        duration_s=2.7,
                        label="Test głośności (L+R)",
                        playback_fn=lambda: rc.play_only_stereo(stereo, output_device=self._rc_out_dev),
                        is_mmm=False,
                    )
                else:
                    rec = rc.play_and_record_mmm(
                        channel="LR",
                        input_device=self._rc_in_dev,
                        output_device=self._rc_out_dev,
                        duration_s=2.5,
                    )
                return rc.evaluate_level_check(rec)

            info = await asyncio.to_thread(_run)
            self._rc_level_check_msg = info["message"]
            self._rc_status_text = info["message"]
            self._rc_prog_lbl = info["message"]
            self._toast(info["message"], T.ACCENT_GREEN if info["status"] == "ok" else T.ACCENT_AMBER)
        except Exception as exc:
            self._rc_level_check_msg = f"⚠ Błąd testu głośności: {exc}"
            self._rc_status_text = self._rc_level_check_msg
            self._toast(self._rc_level_check_msg, T.ACCENT_RED)
        finally:
            self._rc_measuring = False
            self._rc_prog_val = 0.0
            self._render_active_tab()
            self.page.update()

    def _open_mic_cal_dialog(self) -> None:
        tf = ft.TextField(
            multiline=True,
            min_lines=6,
            max_lines=12,
            width=480,
            hint_text="Wklej zawartość pliku .cal / .txt (np. dla Behringer ECM8000 / UMIK-1: częstotliwość_Hz dB)...",
            text_size=11,
        )

        def _load_iphone16(_e: Any) -> None:
            _, txt = next(iter(rc.BUILTIN_MIC_CAL_TEXTS.items()))
            tf.value = txt
            self._rc_mic_cal = rc.parse_mic_cal_text(txt)
            self._rc_mic_cal_name = "iPhone 16"
            self.page.pop_dialog()
            self._render_active_tab()
            self._toast("Wczytano profil kalibracyjny mikrofonu iPhone 16!")
            self.page.update()

        def _save(_e: Any) -> None:
            txt = (tf.value or "").strip()
            if not txt:
                self._rc_mic_cal = None
                self._rc_mic_cal_name = ""
                self.page.pop_dialog()
                self._render_active_tab()
                self._toast("Usunięto plik kalibracyjny mikrofonu.")
                self.page.update()
                return
            try:
                self._rc_mic_cal = rc.parse_mic_cal_text(txt)
                self._rc_mic_cal_name = "własny .cal"
                self.page.pop_dialog()
                self._render_active_tab()
                self._toast(f"Wczytano kalibrację mikrofonu ({len(self._rc_mic_cal[0])} punktów).")
                self.page.update()
            except Exception as exc:
                self._toast(str(exc), T.ACCENT_RED)

        dlg = ft.AlertDialog(
            title=ft.Text("Kalibracja mikrofonu (.cal / iPhone 16)"),
            content=ft.Column(
                tight=True,
                spacing=8,
                controls=[
                    ft.Button(
                        "Wczytaj gotowy profil: iPhone 16 / 16 Pro",
                        bgcolor=T.ACCENT_GREEN,
                        color="#09120B",
                        on_click=_load_iphone16,
                    ),
                    tf,
                ],
            ),
            actions=[
                ft.TextButton("Wyczyść", on_click=lambda _: (setattr(tf, "value", ""), _save(None))),
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.Button("Zastosuj", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=_save),
            ],
        )
        self.page.show_dialog(dlg)

    def _open_car_30band_eq_dialog(self) -> None:
        if not (self._rc_before_l_list and self._rc_before_r_list):
            return
        if self._rc_last_corr_l is not None and self._rc_last_corr_r is not None:
            corr_l = self._rc_last_corr_l
            corr_r = self._rc_last_corr_r
        else:
            bl = rc.average_measurements(self._rc_before_l_list)
            br = rc.average_measurements(self._rc_before_r_list)
            corr_l = rc.compute_correction_target(bl.curve_db, target_mode=self._rc_target_mode)
            corr_r = rc.compute_correction_target(br.curve_db, target_mode=self._rc_target_mode)

        rows = rc.compute_30band_graphic_eq(corr_l, corr_r)
        lines = ["Częst. (Hz)   |  Średnia (Stereo)  |  Lewy    |  Prawy", "-" * 56]
        for r in rows:
            f_txt = f"{int(r['freq_hz'])} Hz" if r["freq_hz"] >= 100 else f"{r['freq_hz']:g} Hz"
            lines.append(f"{f_txt:<13} |  {r['avg_db']:+6.1f} dB         | {r['left_db']:+6.1f} dB | {r['right_db']:+6.1f} dB")
        table_txt = "\n".join(lines)

        dlg = ft.AlertDialog(
            title=ft.Text("Tabela EQ 30 pasm (1/3 oktawy — Radio samochodowe)"),
            content=ft.Container(
                width=500,
                height=420,
                content=ft.Column(
                    spacing=8,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Text(
                            "Przepisz kolumnę 'Średnia (Stereo)' (lub osobno Lewy/Prawy, jeśli radio wspiera) na 30-pasmowy korektor, "
                            "a następnie zrób 'Weryfikuj LEWY/PRAWY (po)' metodą ósemek (MMM)!",
                            size=12,
                            color=T.TEXT_SECONDARY,
                        ),
                        ft.Text(table_txt, font_family="Consolas, monospace", size=12, selectable=True),
                    ],
                ),
            ),
            actions=[ft.Button("Zamknij", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.pop_dialog())],
        )
        self.page.show_dialog(dlg)

    def _open_export_room_apo_dialog(self) -> None:
        if self._rc_last_cal_res is None:
            return
        res = self._rc_last_cal_res.opt_result
        txt = (
            f"# BP1048 Room EQ — Export dla Equalizer APO (iteracja {self._rc_iteration}, krzywa: {self._rc_target_mode})\n"
            f"Preamp: {res.recommended_pre_gain_db:+.2f} dB\n\n"
            + apo.export_combined_apo_text(res.left_eq, res.right_eq, main_state=res.main_eq)
        )
        out_path = Path.cwd() / "room_eq_apo.txt"
        try:
            out_path.write_text(txt, encoding="utf-8")
            saved_note = f"Zapisano plik Equalizer APO w: {out_path}"
        except Exception:
            saved_note = "Skopiuj poniższy plik konfiguracji Equalizer APO (.txt):"

        dlg = ft.AlertDialog(
            title=ft.Text("Eksport pomiaru Room EQ → Equalizer APO (.txt)"),
            content=ft.Container(
                width=580,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[
                        ft.Text(saved_note, size=12, color=T.ACCENT_GREEN),
                        ft.TextField(value=txt, multiline=True, read_only=True, min_lines=10, max_lines=16, text_size=11),
                    ],
                ),
            ),
            actions=[ft.Button("Zamknij", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.pop_dialog())],
        )
        self.page.show_dialog(dlg)

    async def _async_measure_channel(
        self, channel: str, verify_after: bool = False, auto_advance: bool = False
    ) -> None:
        if self._rc_measuring:
            return
        self._rc_measuring = True
        is_mmm = self._rc_method == "mmm"
        dur_s = 12.0 if is_mmm else 4.0
        mode_lbl = "WERYFIKACJA PO" if verify_after else "PRZED korekcją"
        src_lbl = "iPhone 16 (Wi-Fi)" if self._rc_use_remote_mic else "lokalny mikrofon"

        try:
            # 3-second preparation countdown (synced to both app & iPhone Safari!)
            for sec in (3, 2, 1):
                self._rc_prog_val = 0.0
                self._rc_prog_lbl = f"Przygotuj mikrofon ({channel} • {mode_lbl})... start za {sec} s"
                self.remote_mic.set_wizard_state(
                    f"Odliczanie • Kanał {channel}",
                    f"Start za {sec}...",
                    "Ustaw dolny mikrofon na wysokości uszu i zachowaj ciszę.",
                    phase=f"⏱ Start za {sec} s...",
                )
                self._render_active_tab()
                self.page.update()
                await asyncio.sleep(0.85)

            self._rc_status_text = (
                f"Trwa pomiar MMM {channel} [{mode_lbl} • {src_lbl}] — 12 s różowego szumu. Zataczaj powolne ÓSEMKI wokół głowy!"
                if is_mmm
                else f"Trwa pomiar Sweep {channel} [{mode_lbl} • {src_lbl}] — 4 s... Trzymaj mikrofon nieruchomo."
            )
            self._render_active_tab()
            self.page.update()

            stop_ticker = asyncio.Event()

            async def _progress_ticker() -> None:
                import time as _t
                t0 = _t.monotonic()
                while not stop_ticker.is_set():
                    el = _t.monotonic() - t0
                    frac = min(1.0, max(0.0, el / dur_s))
                    rem = max(0.0, dur_s - el)
                    if is_mmm:
                        w = (el / 4.0) * math.pi * 2.0
                        x = math.sin(w)
                        y = math.sin(2.0 * w)
                        if x < -0.35:
                            cue = "⬅ Przesuń mikrofon w LEWO wokół głowy"
                        elif x > 0.35:
                            cue = "➡ Przesuń mikrofon w PRAWO wokół głowy"
                        elif y < 0:
                            cue = "⬆ Przejdź przez ŚRODEK lekko w GÓRĘ"
                        else:
                            cue = "⬇ Przejdź przez ŚRODEK lekko w DÓŁ"
                        lbl = f"{int(frac * 100)}% • Pozostało {rem:.1f} s  |  {cue}"
                    else:
                        lbl = f"{int(frac * 100)}% • Pozostało {rem:.1f} s  |  Trzymaj mikrofon nieruchomo..."
                    self._rc_prog_val = frac
                    self._rc_prog_lbl = lbl
                    try:
                        self.rc_prog_bar.value = frac
                        self.rc_prog_bar.visible = True
                        self.rc_prog_txt.value = lbl
                        self.rc_prog_txt.visible = True
                        self.rc_prog_bar.update()
                        self.rc_prog_txt.update()
                    except Exception:
                        pass
                    await asyncio.sleep(0.14)

            def _run() -> rc.SweepMeasurement:
                saved_en: list[tuple[int, int]] = []
                # Bypass EQ blocks during BEFORE measurement so we measure the raw room
                if not verify_after and self.full_state and self.device.connected:
                    for e in self._effects_by_type(proto.TYPE_EQ):
                        if any(k in e["name"].lower() for k in ("main", "left", "right")) and e["state"].get("enabled"):
                            saved_en.append((e["effect_id"], 1))
                            self.device.write_param_u16(e["effect_id"], 0, 0)
                try:
                    if is_mmm:
                        if self._rc_use_remote_mic:
                            pink = rc.generate_pink_noise(duration_s=12.0)
                            stereo = rc.build_stereo_signal(pink, channel=channel, tail_s=0.25)
                            rec = self.remote_mic.record_with_playback(
                                duration_s=12.2,
                                label=f"MMM {channel} ({mode_lbl})",
                                playback_fn=lambda: rc.play_only_stereo(stereo, output_device=self._rc_out_dev),
                                is_mmm=True,
                            )
                        else:
                            rec = rc.play_and_record_mmm(
                                channel=channel,
                                input_device=self._rc_in_dev,
                                output_device=self._rc_out_dev,
                                duration_s=12.0,
                            )
                        return rc.analyze_pink_noise_mmm(rec, mic_cal=self._rc_mic_cal)
                    else:
                        if self._rc_use_remote_mic:
                            sweep, inv = rc.generate_log_sweep(duration_s=4.0)
                            stereo = rc.build_stereo_signal(sweep, channel=channel, tail_s=0.45)
                            rec = self.remote_mic.record_with_playback(
                                duration_s=4.5,
                                label=f"Sweep {channel} ({mode_lbl})",
                                playback_fn=lambda: rc.play_only_stereo(stereo, output_device=self._rc_out_dev),
                                is_mmm=False,
                            )
                        else:
                            rec, inv = rc.play_and_record_sweep(
                                channel=channel,
                                input_device=self._rc_in_dev,
                                output_device=self._rc_out_dev,
                                duration_s=4.0,
                            )
                        return rc.analyze_sweep_full(rec, inv, mic_cal=self._rc_mic_cal)
                finally:
                    for eid, prev in saved_en:
                        try:
                            self.device.write_param_u16(eid, 0, prev)
                        except Exception:
                            pass

            ticker_task = asyncio.create_task(_progress_ticker())
            try:
                meas = await asyncio.to_thread(_run)
            finally:
                stop_ticker.set()
                try:
                    await ticker_task
                except Exception:
                    pass

            if verify_after:
                if channel == "L":
                    self._rc_after_l_list.append(meas)
                else:
                    self._rc_after_r_list.append(meas)
                if self._rc_after_l_list and self._rc_after_r_list:
                    ref_l = self._rc_before_l_list[0].peak_time_ms if self._rc_before_l_list else self._rc_after_l_list[0].peak_time_ms
                    ref_r = self._rc_before_r_list[0].peak_time_ms if self._rc_before_r_list else self._rc_after_r_list[0].peak_time_ms
                    ep = rc.compute_echo_position(self._rc_after_l_list[-1], self._rc_after_r_list[-1], ref_l, ref_r)
                    if ep["valid"]:
                        self._rc_echo_hint = str(ep["summary"])
            else:
                if channel == "L":
                    self._rc_before_l_list.append(meas)
                    if auto_advance and self._wiz_step == 2:
                        self._wiz_step = 3
                else:
                    self._rc_before_r_list.append(meas)
                    if auto_advance and self._wiz_step == 3:
                        self._wiz_step = 4
                if self._rc_before_l_list and self._rc_before_r_list:
                    ep = rc.compute_echo_position(
                        self._rc_before_l_list[-1],
                        self._rc_before_r_list[-1],
                        self._rc_before_l_list[0].peak_time_ms,
                        self._rc_before_r_list[0].peak_time_ms,
                    )
                    if ep["valid"]:
                        pts_guide = ["Środek (baza)", "Przód (+20 cm)", "Lewo (-25 cm)", "Prawo (+25 cm)", "Tył (-20 cm)"]
                        nxt = pts_guide[min(len(pts_guide) - 1, min(len(self._rc_before_l_list), len(self._rc_before_r_list)))]
                        self._rc_echo_hint = f"{ep['summary']}  •  Następny sugerowany punkt (Sweep): {nxt}"

            mn, mx = float(meas.curve_db.min()), float(meas.curve_db.max())
            t_info = "" if math.isnan(meas.peak_time_ms) else f", impuls {meas.peak_time_ms:.2f} ms"
            self._rc_status_text = f"Zakończono pomiar {channel} ({mode_lbl}): odchyłki {mn:+.1f} .. {mx:+.1f} dB{t_info}."
            self._rc_prog_lbl = f"✓ Pomiar kanału {channel} ({mode_lbl}) zakończony!"
            self._rc_prog_val = 1.0
            self._toast(f"Zmierzono kanał {channel}!")
        except Exception as exc:
            self._rc_status_text = f"Błąd pomiaru kanału {channel}: {exc}"
            self._rc_prog_lbl = f"⚠ Błąd pomiaru: {exc}"
            self._toast(f"Błąd pomiaru: {exc}", T.ACCENT_RED)
        finally:
            self._rc_measuring = False
            self._render_active_tab()
            self.page.update()

    async def _async_calibrate_and_apply(self, refine: bool = False, auto_advance: bool = False) -> None:
        if refine:
            if not (self._rc_after_l_list and self._rc_after_r_list and self._rc_last_corr_l is not None):
                return
            src_l = rc.average_measurements(self._rc_after_l_list)
            src_r = rc.average_measurements(self._rc_after_r_list)
            prior_l, prior_r = self._rc_last_corr_l, self._rc_last_corr_r
        else:
            if not (self._rc_before_l_list and self._rc_before_r_list):
                return
            src_l = rc.average_measurements(self._rc_before_l_list)
            src_r = rc.average_measurements(self._rc_before_r_list)
            prior_l, prior_r = None, None

        self._rc_status_text = "Wyliczanie optymalnej korekcji (Main+L+R + tabela 30 pasm + balans stereofonii)..."
        self._render_active_tab()
        self.page.update()
        try:
            cal = await asyncio.to_thread(
                rc.calibrate_from_measurements,
                src_l,
                src_r,
                self._rc_target_mode,
                40.0,
                16000.0,
                8.0,
                prior_l,
                prior_r,
                0.75,
                self._rc_last_pre_l if refine else 0.0,
                self._rc_last_pre_r if refine else 0.0,
            )
            import numpy as np
            self._rc_last_cal_res = cal
            self._rc_last_corr_l = np.array(cal.target_corr_l, dtype=np.float64)
            self._rc_last_corr_r = np.array(cal.target_corr_r, dtype=np.float64)
            self._rc_last_pre_l = float(cal.opt_result.left_eq.pre_gain_db)
            self._rc_last_pre_r = float(cal.opt_result.right_eq.pre_gain_db)
            self._rc_iteration = (self._rc_iteration + 1) if refine else 1

            res = cal.opt_result
            if self.full_state and self.device.connected:
                eqs = self._effects_by_type(proto.TYPE_EQ)
                gains = self._effects_by_type(proto.TYPE_GAIN)
                m_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
                l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
                r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
                pre_g = next((g for g in gains if g["name"].lower() == "pre gain"), None)
                post_g = next((g for g in gains if g["name"].lower() == "post gain"), None)
                if m_eff:
                    m_eff["state"] = await asyncio.to_thread(self.device.write_eq, m_eff["effect_id"], res.main_eq)
                if l_eff:
                    l_eff["state"] = await asyncio.to_thread(self.device.write_eq, l_eff["effect_id"], res.left_eq)
                if r_eff:
                    r_eff["state"] = await asyncio.to_thread(self.device.write_eq, r_eff["effect_id"], res.right_eq)
                if pre_g:
                    pre_g["state"] = await asyncio.to_thread(self.device.write_gain, pre_g["effect_id"], abs(res.recommended_pre_gain_db) >= 0.05, False, res.recommended_pre_gain_db)
                if post_g:
                    comp = min(12.0, max(0.0, -res.recommended_pre_gain_db))
                    post_g["state"] = await asyncio.to_thread(self.device.write_gain, post_g["effect_id"], comp >= 0.05, False, comp)

                self._rc_status_text = (
                    f"Wgrano korekcję do Arylica (iteracja {self._rc_iteration})! L RMSE={res.rmse_l_db:.2f} dB, R RMSE={res.rmse_r_db:.2f} dB | "
                    f"Balans L={res.left_eq.pre_gain_db:+.2f} dB / R={res.right_eq.pre_gain_db:+.2f} dB | "
                    f"Kliknij 'Weryfikuj LEWY/PRAWY (po)', aby sprawdzić efekt!"
                )
                self._toast(f"Wgrano Room EQ (iteracja {self._rc_iteration})! Zrób pomiar weryfikacyjny PO.")
            else:
                self._rc_status_text = (
                    f"Wyliczono korekcję offline / Samochód (iteracja {self._rc_iteration})! "
                    f"Kliknij 'Tabela EQ 30 pasm (Samochód)', ustaw suwaki w radiu i zrób 'Weryfikuj LEWY/PRAWY (po)'!"
                )
                self._toast("Wyliczono korekcję! Otwórz 'Tabela EQ 30 pasm (Samochód)'.")

            self.eq_draft = None
            if refine:
                # Clear old PO series so user can immediately measure the newly refined filters!
                self._rc_after_l_list.clear()
                self._rc_after_r_list.clear()
            if auto_advance and self._wiz_step == 4:
                self._wiz_step = 5
            self._render_active_tab()
            self.page.update()
        except Exception as exc:
            self._rc_status_text = f"Błąd kalibracji: {exc}"
            self._render_active_tab()
            self._toast(f"Błąd kalibracji: {exc}", T.ACCENT_RED)
            self.page.update()

    # -----------------------------------------------------------------------
    # TAB 2: SPDIF & I/O Extension Modes
    # -----------------------------------------------------------------------
    def _build_tab_io(self) -> ft.Control:
        if not self.full_state:
            return ft.Text("Połącz się najpierw z urządzeniem.", color=T.TEXT_SECONDARY)

        blocks = self._effects_by_type(*proto.USER_EFFECT_TYPES)
        controls: list[ft.Control] = []

        spdif_block = next((b for b in blocks if "spdif" in b["name"].lower()), None)
        if spdif_block and spdif_block["state"].get("params"):
            p0 = spdif_block["state"]["params"][0]
            cur_lbl = p0.get("value_label", "")
            tiles = [
                ("SPDIF IN", "Wejście optyczne (SPDIF IN)", "Płytka SPDIF Input (TV / PC → wzmacniacz)"),
                ("SPDIF OUT", "Wyjście optyczne (SPDIF OUT)", "Płytka SPDIF Output (wzmacniacz → zewnętrzny DAC)"),
                ("NOT USED", "Wyłączone (NOT USED)", "Brak podłączonej płytki optycznej"),
            ]
            mobile = self._is_mobile()
            tile_controls = []
            for opt_lbl, title, desc in tiles:
                is_act = cur_lbl == opt_lbl
                tile_controls.append(
                    ft.Container(
                        expand=not mobile,
                        padding=14,
                        bgcolor="#122B1E" if is_act else T.BG_ELEVATED,
                        border=ft.Border.all(2 if is_act else 1, T.ACCENT_GREEN if is_act else T.BORDER_SUBTLE),
                        border_radius=12,
                        ink=True,
                        on_click=lambda _e, blk=spdif_block, lbl=opt_lbl, opts=p0["options"]: self.page.run_task(
                            self._async_set_spdif, blk, lbl, opts
                        ),
                        content=ft.Column(
                            spacing=4,
                            controls=[
                                ft.Text(title, size=14, weight=ft.FontWeight.W_700, color=T.TEXT_PRIMARY),
                                ft.Text(desc, size=12, color=T.TEXT_SECONDARY),
                            ],
                        ),
                    )
                )
            controls.append(
                T.card(
                    content=ft.Column(
                        spacing=10,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Text("Złącze optyczne (PIN: SPDIF)", size=16, weight=ft.FontWeight.W_700),
                                    ft.Container(
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                                        border_radius=T.RADIUS_PILL,
                                        bgcolor="#220A84FF",
                                        content=ft.Text(f"Aktualnie: {cur_lbl}", size=12, color=T.ACCENT_BLUE, weight=ft.FontWeight.W_600),
                                    ),
                                ],
                            ),
                            ft.Text("Po zmianie trybu SPDIF kliknij 'Zapisz Flash' i zrestartuj zasilanie wzmacniacza.", size=12, color=T.TEXT_SECONDARY),
                            ft.Column(controls=tile_controls, spacing=8) if mobile else ft.Row(controls=tile_controls, spacing=10),
                        ],
                    )
                )
            )

        block_cards: list[ft.Control] = []
        for b in blocks:
            st = b["state"]
            chk = ft.Checkbox(label="Blok aktywny", value=bool(st.get("enabled", False)))
            p_getters: list[tuple[int, Callable[[], int]]] = []
            p_rows: list[ft.Control] = [chk]
            for p in st.get("params", []):
                sel = int(p["selector"])
                if p["type"] == "select":
                    dd = ft.Dropdown(
                        value=str(p["value"]),
                        dense=True,
                        expand=True,
                        bgcolor=T.BG_ELEVATED,
                        border_color=T.BORDER_SUBTLE,
                        options=[ft.DropdownOption(key=str(i), text=f"{i}: {o}") for i, o in enumerate(p.get("options", []))],
                    )
                    p_getters.append((sel, lambda d=dd: int(d.value or "0")))
                    p_rows.append(ft.Row(controls=[ft.Text(p["name"] + ":", width=90, color=T.TEXT_SECONDARY), dd]))
                elif p["type"] == "bool":
                    cb = ft.Checkbox(label=p["name"], value=bool(p["value"]))
                    p_getters.append((sel, lambda c=cb: 1 if c.value else 0))
                    p_rows.append(cb)

            p_rows.append(
                ft.Row(
                    alignment=ft.MainAxisAlignment.END,
                    controls=[
                        ft.Button(
                            "Zastosuj",
                            bgcolor=T.ACCENT_BLUE,
                            color=T.TEXT_PRIMARY,
                            on_click=lambda _e, blk=b, c=chk, pg=p_getters: self.page.run_task(self._async_apply_user_block, blk, bool(c.value), pg),
                        )
                    ],
                )
            )
            block_cards.append(
                T.card(
                    content=ft.Column(
                        spacing=8,
                        controls=[ft.Text(f"{b['name']} ({b['effect_id_hex']})", size=14, weight=ft.FontWeight.W_700), *p_rows],
                    )
                )
            )

        controls.append(ft.Column(controls=block_cards, spacing=10))
        return ft.Column(controls=controls, spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)

    async def _async_set_spdif(self, blk: dict[str, Any], target_lbl: str, opts: list[str]) -> None:
        if target_lbl not in opts:
            return
        idx = opts.index(target_lbl)
        try:
            blk["state"] = await asyncio.to_thread(self.device.write_user_effect, blk["effect_id"], True, {1: idx})
            self._render_active_tab()
            self._toast(f"PIN: SPDIF → {target_lbl}. Kliknij 'Zapisz Flash' i zrestartuj zasilanie!")
            self.page.update()
        except Exception as exc:
            self._toast(f"Błąd SPDIF: {exc}", T.ACCENT_RED)

    async def _async_apply_user_block(self, blk: dict[str, Any], enabled: bool, p_getters: list[tuple[int, Callable[[], int]]]) -> None:
        pmap = {sel: fn() for sel, fn in p_getters}
        try:
            blk["state"] = await asyncio.to_thread(self.device.write_user_effect, blk["effect_id"], enabled, pmap)
            self._render_active_tab()
            self._toast(f"Zaktualizowano {blk['name']} w RAM.")
            self.page.update()
        except Exception as exc:
            self._toast(f"Błąd I/O: {exc}", T.ACCENT_RED)

    # -----------------------------------------------------------------------
    # TAB 3: Delay, Effects & Backup
    # -----------------------------------------------------------------------
    def _build_tab_fx(self) -> ft.Control:
        if not self.full_state:
            return ft.Text("Połącz się najpierw z urządzeniem.", color=T.TEXT_SECONDARY)

        fx_descriptions = {
            proto.TYPE_DELAY: "Opóźnienie czasowe kanału Mono (subwoofer). Pozwala zgrać fazowo subwoofer z kolumnami L/R (1 ms ≈ 34,3 cm).",
            proto.TYPE_VIRTUAL_BASS: "Wirtualny bas (psychoakustyka) — generuje harmoniczne niskich tonów, dzięki czemu mniejsze kolumny sprawiają wrażenie głębszego basu.",
            proto.TYPE_MV3D_PLUS: "Efekt przestrzenny 3D (MVSilicon 3D Plus) — sztucznie powiększa scenę dźwiękową. Do precyzyjnej stereofonii i pomiarów zalecane OFF.",
            proto.TYPE_STEREO_WIDEN: "Poszerzenie bazy stereo (Stereo Widen) — zwiększa separację kanałów L/R kosztem ostrości centrum sceny. Do kalibracji zalecane OFF.",
            proto.TYPE_EXCITER: "Harmoniczny Exciter — dodaje wyższe harmoniczne, rozjaśniając wokal i górę pasma (uwaga: zmienia naturalną barwę).",
            proto.TYPE_DRC: "Kompresor dynamiki (DRC — Dynamic Range Control) — zmniejsza różnicę między cichymi a głośnymi dźwiękami i ogranicza szczyty (przydatny przy cichym słuchaniu w nocy).",
        }

        cards: list[ft.Control] = []
        for eff in self._effects_by_type(proto.TYPE_DELAY, proto.TYPE_VIRTUAL_BASS, proto.TYPE_MV3D_PLUS, proto.TYPE_STEREO_WIDEN, proto.TYPE_EXCITER, proto.TYPE_DRC):
            st = eff["state"]
            eid = eff["effect_id"]
            etype = eff["effect_type"]
            desc = fx_descriptions.get(etype, "Blok przetwarzania DSP układu BP1048.")
            chk = ft.Checkbox(
                label=f"{eff['name']} ({eff['effect_id_hex']})",
                label_style=ft.TextStyle(size=14, weight=ft.FontWeight.W_600),
                value=bool(st.get("enabled", False)),
                on_change=lambda e, ef=eff, e_id=eid: self.page.run_task(self._async_write_fx_param, ef, e_id, 0, 1 if e.control.value else 0, "ON/OFF"),
            )

            param_controls: list[ft.Control] = []

            def _add_int_param(label: str, sel: int, val: int, mn: int, mx: int, step: int = 1, suffix: str = "", w: int = 66) -> None:
                pm, _ = _pm_control(
                    int(val),
                    is_float=False,
                    min_val=mn,
                    max_val=mx,
                    step=step,
                    suffix=suffix,
                    width=w,
                    on_change=lambda v, ef=eff, e_id=eid, s=sel, lb=label: self.page.run_task(self._async_write_fx_param, ef, e_id, s, int(v), lb),
                )
                param_controls.append(
                    ft.Row(
                        spacing=6,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[ft.Text(f"{label}:", size=12, color=T.TEXT_SECONDARY), pm],
                    )
                )

            if etype == proto.TYPE_DELAY:
                _add_int_param("Opóźnienie L", 1, st.get("delay_l_ms", 0), 0, 500, 1, " ms")
                _add_int_param("Opóźnienie R", 2, st.get("delay_r_ms", 0), 0, 500, 1, " ms")
                param_controls.append(
                    ft.Checkbox(
                        label="High Quality (HQ)",
                        value=bool(st.get("hq", False)),
                        on_change=lambda e, ef=eff, e_id=eid: self.page.run_task(self._async_write_fx_param, ef, e_id, 3, 1 if e.control.value else 0, "HQ"),
                    )
                )
            elif etype == proto.TYPE_VIRTUAL_BASS:
                _add_int_param("Cutoff", 1, st.get("cutoff_hz", 80), 30, 300, 5, " Hz")
                _add_int_param("Intensywność", 2, st.get("intensity", 50), 0, 100, 5, "%")
                param_controls.append(
                    ft.Checkbox(
                        label="Enhanced",
                        value=bool(st.get("enhanced", False)),
                        on_change=lambda e, ef=eff, e_id=eid: self.page.run_task(self._async_write_fx_param, ef, e_id, 3, 1 if e.control.value else 0, "Enhanced"),
                    )
                )
            elif etype == proto.TYPE_MV3D_PLUS:
                _add_int_param("Intensywność 3D", 1, st.get("intensity", 50), 0, 100, 5, "%")
            elif etype == proto.TYPE_STEREO_WIDEN:
                _add_int_param("Szerokość bazy", 1, st.get("width", 50), 0, 100, 5, "%")
            elif etype == proto.TYPE_EXCITER:
                _add_int_param("Częstotliwość", 1, st.get("f_cut_hz", 3000), 500, 16000, 100, " Hz", w=74)
                _add_int_param("Dry", 2, st.get("dry", 50), 0, 100, 5, "%")
                _add_int_param("Wet", 3, st.get("wet", 50), 0, 100, 5, "%")
            elif etype == proto.TYPE_DRC:
                _add_int_param("Crossover", 1, st.get("crossover_hz", 1000), 20, 20000, 50, " Hz", w=74)
                _add_int_param("Tryb (Mode)", 2, st.get("mode", 0), 0, 3, 1, "", w=48)
                if "thresholds_db" in st:
                    param_controls.append(
                        ft.Text(
                            f"Progi: {st.get('thresholds_db')} dB | Ratio: {st.get('ratios')} | Attack: {st.get('attacks_ms')} ms | Release: {st.get('releases_ms')} ms",
                            size=11,
                            color=T.TEXT_MUTED,
                        )
                    )

            cards.append(
                T.card(
                    padding=12,
                    content=ft.Column(
                        spacing=8,
                        controls=[
                            chk,
                            ft.Container(
                                padding=ft.Padding.only(left=34),
                                content=ft.Text(desc, size=12, color=T.TEXT_SECONDARY),
                            ),
                            *(
                                [
                                    ft.Container(
                                        padding=ft.Padding.only(left=34, top=2),
                                        content=ft.Row(
                                            wrap=True,
                                            spacing=14,
                                            run_spacing=8,
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            controls=param_controls,
                                        ),
                                    )
                                ]
                                if param_controls
                                else []
                            ),
                        ],
                    ),
                )
            )

        return ft.Column(controls=cards, spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)

    async def _async_write_fx_param(self, eff: dict[str, Any], eid: int, selector: int, value: int, label: str = "") -> None:
        try:
            eff["state"] = await asyncio.to_thread(self.device.write_param_u16, eid, selector, int(value))
            self._toast(f"{eff['name']} ({label}): {value}")
        except Exception as exc:
            self._toast(f"Błąd efektu: {exc}", T.ACCENT_RED)

    # -----------------------------------------------------------------------
    # TAB 3: USB Diagnostics (Desktop & Android OTG PoC)
    # -----------------------------------------------------------------------
    def _build_tab_diagnostics(self) -> ft.Control:
        diag = self.device.diagnostics()
        self.txt_diag = ft.Text(
            json.dumps(diag, indent=2, ensure_ascii=False),
            font_family="Consolas, monospace",
            size=12,
            selectable=True,
            color=T.TEXT_SECONDARY,
        )
        return ft.Column(
            spacing=12,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            controls=[
                T.card(
                    content=ft.Column(
                        spacing=10,
                        controls=[
                            ft.Text("Diagnostyka USB HID (Desktop & Android OTG)", size=16, weight=ft.FontWeight.W_700),
                            ft.Row(
                                wrap=True,
                                spacing=8,
                                controls=[
                                    ft.Button("Rozłącz i połącz ponownie", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.run_task(self._async_reconnect)),
                                    ft.Button("Test odczytu/zapisu (odwracalny)", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda _: self.page.run_task(self._async_usb_self_test)),
                                ],
                            ),
                            ft.Container(
                                bgcolor="#0B0D13",
                                border=ft.Border.all(1, T.BORDER_SUBTLE),
                                border_radius=10,
                                padding=12,
                                content=self.txt_diag,
                            ),
                        ],
                    )
                )
            ],
        )

    async def _async_reconnect(self) -> None:
        await asyncio.to_thread(self.device.close)
        await self._async_load_state()
        self._toast("Połączono ponownie z urządzeniem.")

    async def _async_usb_self_test(self) -> None:
        try:
            def _test() -> str:
                if not self.device.connected:
                    self.device.open()
                sys_info = self.device.get_system_info()
                eqs = [e for e in self.device.catalog if e.effect_type == proto.TYPE_EQ]
                if not eqs:
                    return f"System OK ({sys_info['raw_hex']}), brak bloków EQ."
                target = eqs[0]
                orig = self.device.read_effect(target.effect_id)
                after = self.device.write_eq(target.effect_id, proto.EqState.from_dict(orig))
                ok = orig == after
                return f"System={sys_info['raw_hex']} | Read/Write roundtrip na {target.name}: {'OK (100% zgodność)' if ok else 'ROZBIEŻNOŚĆ'}"

            msg = await asyncio.to_thread(_test)
            self._toast(msg)
        except Exception as exc:
            self._toast(f"Test USB nieudany: {exc}", T.ACCENT_RED)

    # -----------------------------------------------------------------------
    # Dialogs: Presets, Flash, Add+Refit Filter, Import APO, Smart Split, Export APO
    # -----------------------------------------------------------------------
    async def _async_load_preset(self) -> None:
        path = self.dd_user_preset.value
        if not path:
            return
        try:
            data = preset_mgr.load_user_preset(path)
            pname = data.get("preset_name", Path(path).stem)
            snap_effects = data.get("effects", [])

            # 1. INSTANT chart & table preview update (before USB write finishes!)
            if self.full_state and snap_effects:
                by_id = {e["effect_id"]: e for e in snap_effects if "effect_id" in e}
                by_name = {e["name"].lower(): e for e in snap_effects if "name" in e}
                for cur in self.full_state["effects"]:
                    src = by_id.get(cur["effect_id"]) or by_name.get(cur["name"].lower())
                    if src and "state" in src:
                        cur["state"] = copy.deepcopy(src["state"])
                self.eq_draft = None
                self._dsp_synced = False
                self._dsp_sync_label = "Wysyłanie do Arylica..."
                self._render_active_tab()
                self.page.update()

            # 2. Send preset to Arylic RAM in background, then flip sync checkbox to OK!
            count = await asyncio.to_thread(self.device.apply_effects_snapshot, snap_effects)
            self._set_dsp_sync_state(True, "Zgodny z DSP (OK)")
            self._toast(f"✓ OK — Preset '{pname}' wgrany do RAM Arylica ({count} bloków)!", T.ACCENT_GREEN)
        except Exception as exc:
            self._set_dsp_sync_state(False, "Błąd synchronizacji!")
            self._toast(f"Błąd presetu: {exc}", T.ACCENT_RED)

    def _open_save_preset_dialog(self) -> None:
        tf = ft.TextField(label="Nazwa presetu", autofocus=True, hint_text="np. Biurko - SoundID")

        async def _do_save(_e: Any) -> None:
            name = (tf.value or "").strip()
            if not name:
                return
            self.page.pop_dialog()
            fresh = await asyncio.to_thread(self.device.read_all)
            p = preset_mgr.save_user_preset(name, fresh)
            self._refresh_presets_dropdown()
            self.dd_user_preset.value = str(p)
            self._toast(f"Zapisano preset '{name}'.")
            self.page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Zapisz preset DSP"),
            content=tf,
            actions=[
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.Button("Zapisz", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda e: self.page.run_task(_do_save, e)),
            ],
        )
        self.page.show_dialog(dlg)

    def _confirm_save_flash(self) -> None:
        async def _do_flash(_e: Any) -> None:
            self.page.pop_dialog()
            try:
                await asyncio.to_thread(self.device.save_to_flash)
                self._toast("Zapisano na stałe do pamięci Flash wzmacniacza!")
            except Exception as exc:
                self._toast(f"Błąd zapisu do Flash: {exc}", T.ACCENT_RED)

        dlg = ft.AlertDialog(
            title=ft.Text("Zapisz do pamięci Flash"),
            content=ft.Text("Zapisać bieżące ustawienia DSP i trybów I/O na stałe w pamięci Flash wzmacniacza?"),
            actions=[
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.Button("Zapisz do Flash", bgcolor=T.ACCENT_AMBER, color="#111318", on_click=lambda e: self.page.run_task(_do_flash, e)),
            ],
        )
        self.page.show_dialog(dlg)

    def _open_add_filter_dialog(self) -> None:
        if not self.eq_draft:
            return
        active_cnt = sum(1 for f in self.eq_draft["filters"] if f.get("enabled"))
        # FabFilter Q scale: Q=1.000 -> 1.00 oct for PK (and flat Butterworth for LS/HS)
        f_state = {"type": "PK", "freq_hz": 1000, "q_ff": 1.0, "gain_db": -3.0}

        lbl_oct_add = ft.Text(f"({_q_to_oct(_ff_q_to_dsp(1.0, 'PK')):.2f} oct • FF Q)", size=12, color=T.TEXT_SECONDARY)

        def _update_oct_lbl() -> None:
            q_dsp = _ff_q_to_dsp(float(f_state["q_ff"]), str(f_state["type"]))
            lbl_oct_add.value = f"({_q_to_oct(q_dsp):.2f} oct • FF Q)"
            try:
                lbl_oct_add.update()
            except Exception:
                pass

        dd_t = ft.Dropdown(
            value="PK",
            width=190,
            dense=True,
            options=[ft.DropdownOption(key=c, text=FILTER_LABELS[c]) for c in FILTER_CODES],
            on_select=lambda e: (f_state.__setitem__("type", str(e.control.value)), _update_oct_lbl()),
        )

        def _on_q_add(v: float | int) -> None:
            f_state["q_ff"] = float(v)
            _update_oct_lbl()

        pm_f, _ = _pm_control(1000, is_float=False, min_val=10, max_val=24000, step=1, suffix=" Hz", width=74, on_change=lambda v: f_state.__setitem__("freq_hz", int(v)))
        pm_q, _ = _pm_control(1.0, is_float=True, min_val=0.05, max_val=25.0, step=0.05, decimals=3, width=74, on_change=_on_q_add)
        pm_g, _ = _pm_control(-3.0, is_float=True, min_val=-24.0, max_val=24.0, step=0.01, decimals=2, suffix=" dB", width=74, on_change=lambda v: f_state.__setitem__("gain_db", float(v)))

        async def _apply(send_to_dsp: bool = True) -> None:
            self.page.pop_dialog()
            try:
                q_dsp = _ff_q_to_dsp(float(f_state["q_ff"]), str(f_state["type"]))
                new_flt = proto.EqFilter(True, str(f_state["type"]), int(f_state["freq_hz"]), q_dsp, float(f_state["gain_db"]))
                cur_active = sum(1 for f in self.eq_draft["filters"] if f.get("enabled"))
                if cur_active < 10:
                    for i, f in enumerate(self.eq_draft["filters"]):
                        if not f.get("enabled"):
                            self.eq_draft["filters"][i] = new_flt.to_dict()
                            break
                    self.eq_draft["enabled"] = True
                    if send_to_dsp and self.device.connected:
                        await self._async_apply_eq()
                        return
                    self._render_active_tab()
                    self._toast("Dodano filtr w wolny slot (kliknij 'Zastosuj EQ (RAM)', aby wysłać do DSP).")
                    self.page.update()
                    return

                self._toast("Przeliczanie 11 filtrów w limicie 10 pasm...", T.ACCENT_AMBER)

                def _fit() -> tuple[dict[str, Any], float]:
                    all_11 = [proto.EqFilter.from_dict(f) for f in self.eq_draft["filters"] if f.get("enabled")] + [new_flt]
                    freqs = eq_opt.DEFAULT_FREQS
                    target = eq_opt.eval_filter_list_db(all_11, 0.0, freqs)
                    st, curve = eq_opt.fit_peq_bank(target, freqs, max_bands=10, stop_tol_db=0.05)
                    st.pre_gain_db = float(self.eq_draft.get("pre_gain_db", 0.0))
                    rmse = float(((curve - target) ** 2).mean() ** 0.5)
                    return st.to_dict(), rmse

                fitted_dict, rmse = await asyncio.to_thread(_fit)
                fitted_dict["_eid"] = self.selected_eq_id
                self.eq_draft = fitted_dict
                if send_to_dsp and self.device.connected:
                    await self._async_apply_eq()
                    self._toast(f"✓ OK — Upchnięto 11 filtrów w 10 pasmach (RMSE={rmse:.2f} dB) i wysłano do DSP!")
                    return
                self._render_active_tab()
                self._toast(f"Upchnięto 11 filtrów w 10 pasmach (RMSE={rmse:.2f} dB). Kliknij 'Zastosuj EQ (RAM)'.")
                self.page.update()
            except Exception as exc:
                self._toast(f"Błąd dodawania filtra: {exc}", T.ACCENT_RED)

        dlg = ft.AlertDialog(
            title=ft.Text("Dodaj filtr (upchnij w 10 pasmach)" if active_cnt >= 10 else "Dodaj filtr"),
            content=ft.Column(
                tight=True,
                spacing=8,
                controls=[
                    ft.Text("Wszystkie 10 pasm zajęte — krzywa 11 filtrów zostanie przeliczona do 10 pasm." if active_cnt >= 10 else f"Aktywnych pasm: {active_cnt}/10", size=12, color=T.ACCENT_AMBER if active_cnt >= 10 else T.TEXT_SECONDARY),
                    ft.Row(controls=[ft.Text("Typ:", width=90), dd_t]),
                    ft.Row(controls=[ft.Text("Częstotliwość:", width=90), pm_f]),
                    ft.Row(controls=[ft.Text("Q (FabFilter):", width=90), pm_q, lbl_oct_add], spacing=6),
                    ft.Row(controls=[ft.Text("Gain:", width=90), pm_g]),
                ],
            ),
            actions=[
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.OutlinedButton("Tylko podgląd", on_click=lambda _e: self.page.run_task(_apply, False)),
                ft.Button("Dodaj i wyślij do DSP", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda _e: self.page.run_task(_apply, True)),
            ],
        )
        self.page.show_dialog(dlg)

    def _open_apo_import_dialog(self) -> None:
        tf = ft.TextField(
            multiline=True,
            min_lines=8,
            max_lines=14,
            hint_text="Wklej zawartość pliku Equalizer APO (.txt)...",
            text_size=12,
            width=540,
        )

        async def _do_import(_e: Any) -> None:
            txt = (tf.value or "").strip()
            if not txt:
                return
            self.page.pop_dialog()
            parsed = apo.parse_apo_text(txt)
            chs = parsed["channels"]
            eqs = self._effects_by_type(proto.TYPE_EQ)
            try:
                if "L" in chs or "R" in chs:
                    if "L" in chs:
                        e_l = next((e for e in eqs if "left" in e["name"].lower()), None)
                        if e_l:
                            e_l["state"] = await asyncio.to_thread(self.device.write_eq, e_l["effect_id"], proto.EqState.from_dict(chs["L"]["eq_state"]))
                    if "R" in chs:
                        e_r = next((e for e in eqs if "right" in e["name"].lower()), None)
                        if e_r:
                            e_r["state"] = await asyncio.to_thread(self.device.write_eq, e_r["effect_id"], proto.EqState.from_dict(chs["R"]["eq_state"]))
                    self._toast("Wgrano filtry APO dla kanałów Left / Right!")
                elif self.selected_eq_id is not None:
                    first = next(iter(chs.values()))
                    eff = self._find_effect(self.selected_eq_id)
                    updated = await asyncio.to_thread(self.device.write_eq, self.selected_eq_id, proto.EqState.from_dict(first["eq_state"]))
                    if eff:
                        eff["state"] = updated
                    self._toast(f"Wgrano {first['filter_count']} filtrów APO.")
                self.eq_draft = None
                self._render_active_tab()
                self.page.update()
            except Exception as exc:
                self._toast(f"Błąd importu APO: {exc}", T.ACCENT_RED)

        dlg = ft.AlertDialog(
            title=ft.Text("Import Equalizer APO (.txt)"),
            content=tf,
            actions=[
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.Button("Wgraj do DSP", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda e: self.page.run_task(_do_import, e)),
            ],
        )
        self.page.show_dialog(dlg)

    def _open_smart_split_dialog(self) -> None:
        tf_l = ft.TextField(label="Filtry APO — Lewy (np. 15–30 filtrów)", multiline=True, min_lines=6, max_lines=10, text_size=11, expand=True)
        tf_r = ft.TextField(label="Filtry APO — Prawy (np. 15–30 filtrów)", multiline=True, min_lines=6, max_lines=10, text_size=11, expand=True)
        chk_pg = ft.Checkbox(label="Ustaw Pre Gain + kompensujący Post Gain (stała głośność)", value=True)
        lbl_status = ft.Text("Wklej filtry L i R (lub jeden wspólny plik w lewym polu) i kliknij Przelicz i wgraj.", size=12, color=T.TEXT_SECONDARY)

        async def _do_split(_e: Any) -> None:
            tl = (tf_l.value or "").strip()
            tr = (tf_r.value or "").strip()
            if not tl and not tr:
                return
            if not tr:
                parsed = apo.parse_apo_text(tl)["channels"]
                ch_l = parsed.get("L") or next(iter(parsed.values()))
                ch_r = parsed.get("R") or ch_l
            else:
                pl = apo.parse_apo_text(tl)["channels"]
                pr = apo.parse_apo_text(tr)["channels"]
                ch_l = pl.get("L") or next(iter(pl.values()))
                ch_r = pr.get("R") or next(iter(pr.values()))

            lbl_status.value = "Optymalizacja biquadów (Main + Left + Right)..."
            lbl_status.update()

            flts_l = [proto.EqFilter.from_dict(f) for f in ch_l["all_filters"]]
            flts_r = [proto.EqFilter.from_dict(f) for f in ch_r["all_filters"]]
            res = await asyncio.to_thread(
                eq_opt.optimize_split_lr,
                flts_l,
                flts_r,
                float(ch_l["preamp_db"]),
                float(ch_r["preamp_db"]),
            )
            self.page.pop_dialog()

            eqs = self._effects_by_type(proto.TYPE_EQ)
            gains = self._effects_by_type(proto.TYPE_GAIN)
            m_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
            l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
            r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
            pre_g = next((g for g in gains if g["name"].lower() == "pre gain"), None)
            post_g = next((g for g in gains if g["name"].lower() == "post gain"), None)

            if m_eff:
                m_eff["state"] = await asyncio.to_thread(self.device.write_eq, m_eff["effect_id"], res.main_eq)
            if l_eff:
                l_eff["state"] = await asyncio.to_thread(self.device.write_eq, l_eff["effect_id"], res.left_eq)
            if r_eff:
                r_eff["state"] = await asyncio.to_thread(self.device.write_eq, r_eff["effect_id"], res.right_eq)
            if chk_pg.value:
                if pre_g:
                    pre_g["state"] = await asyncio.to_thread(self.device.write_gain, pre_g["effect_id"], abs(res.recommended_pre_gain_db) >= 0.05, False, res.recommended_pre_gain_db)
                if post_g:
                    comp = min(12.0, max(0.0, -res.recommended_pre_gain_db))
                    post_g["state"] = await asyncio.to_thread(self.device.write_gain, post_g["effect_id"], comp >= 0.05, False, comp)

            self.eq_draft = None
            self._render_active_tab()
            self._toast(f"Wgrano Main+L+R (RMSE L={res.rmse_l_db:.2f} dB, R={res.rmse_r_db:.2f} dB)!")
            self.page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Rozłóż >10 filtrów na Main + Left + Right"),
            content=ft.Container(
                width=640,
                content=ft.Column(
                    tight=True,
                    spacing=10,
                    controls=[ft.Row(controls=[tf_l, tf_r], spacing=10), chk_pg, lbl_status],
                ),
            ),
            actions=[
                ft.TextButton("Anuluj", on_click=lambda _: self.page.pop_dialog()),
                ft.Button("Przelicz i wgraj do DSP", bgcolor=T.ACCENT_GREEN, color="#09120B", on_click=lambda e: self.page.run_task(_do_split, e)),
            ],
        )
        self.page.show_dialog(dlg)

    def _export_combined_apo_dialog(self) -> None:
        eqs = self._effects_by_type(proto.TYPE_EQ)
        gains = self._effects_by_type(proto.TYPE_GAIN)
        l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
        r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
        m_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
        txt = apo.export_combined_apo_text(
            proto.EqState.from_dict(l_eff["state"]) if l_eff else None,
            proto.EqState.from_dict(r_eff["state"]) if r_eff else None,
            gains=gains,
            main_state=proto.EqState.from_dict(m_eff["state"]) if m_eff else None,
        )
        out_path = Path.cwd() / "bp1048_LR_gains_apo.txt"
        try:
            out_path.write_text(txt, encoding="utf-8")
            saved_note = f"Zapisano również w: {out_path}"
        except Exception:
            saved_note = "Skopiuj poniższy tekst:"

        dlg = ft.AlertDialog(
            title=ft.Text("Eksport Equalizer APO (L + R + Gainy)"),
            content=ft.Container(
                width=580,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[
                        ft.Text(saved_note, size=12, color=T.ACCENT_GREEN),
                        ft.TextField(value=txt, multiline=True, read_only=True, min_lines=10, max_lines=16, text_size=11),
                    ],
                ),
            ),
            actions=[ft.Button("Zamknij", bgcolor=T.ACCENT_BLUE, color=T.TEXT_PRIMARY, on_click=lambda _: self.page.pop_dialog())],
        )
        self.page.show_dialog(dlg)


def run_flet_app(web: bool = False, host: str = "127.0.0.1", port: int = 8765) -> int:
    def _main(page: ft.Page) -> None:
        Bp1048FletApp(page)

    if web:
        ft.run(_main, view=ft.AppView.WEB_BROWSER, host=host, port=port)
    else:
        ft.run(_main)
    return 0
