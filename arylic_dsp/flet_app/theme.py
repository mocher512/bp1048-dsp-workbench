"""Apple-inspired dark design tokens for BP1048 DSP Workbench (Flet)."""

from __future__ import annotations

import flet as ft

# Surfaces & Borders (Apple macOS/iOS Dark Mode hierarchy)
BG_CANVAS = "#090A0E"
BG_SURFACE = "#14161D"
BG_ELEVATED = "#1C1F2A"
BG_GLASS = "#CC14161D"
BORDER_SUBTLE = "#282D3C"
BORDER_ACCENT = "#3B4259"

# Text
TEXT_PRIMARY = "#F5F7FA"
TEXT_SECONDARY = "#8E95A9"
TEXT_MUTED = "#636A7E"

# Semantic Accents (Apple HIG)
ACCENT_BLUE = "#0A84FF"
ACCENT_GREEN = "#30D158"
ACCENT_AMBER = "#FF9F0A"
ACCENT_RED = "#FF453A"
ACCENT_PURPLE = "#BF5AF2"

RADIUS_CARD = 14
RADIUS_CONTROL = 10
RADIUS_PILL = 999

ANIM_FAST = ft.Animation(140, ft.AnimationCurve.DECELERATE)
ANIM_SMOOTH = ft.Animation(240, ft.AnimationCurve.DECELERATE)


def card(
    content: ft.Control,
    padding: int | ft.Padding = 14,
    bgcolor: str = BG_SURFACE,
    border_color: str = BORDER_SUBTLE,
    expand: bool | int = False,
) -> ft.Container:
    return ft.Container(
        content=content,
        padding=padding,
        bgcolor=bgcolor,
        border=ft.Border.all(1, border_color),
        border_radius=RADIUS_CARD,
        animate=ANIM_FAST,
        expand=expand,
    )
