"""Built-in EQ presets (like ACPWorkbench) and user DSP presets manager."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from .protocol import EqFilter, EqState

if getattr(sys, "frozen", False):
    PRESETS_DIR = Path(sys.executable).resolve().parent / "presets"
else:
    PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"


def _make_eq(pre_gain: float, bands: list[tuple[str, int, float, float]]) -> dict[str, Any]:
    filters: list[EqFilter] = []
    for ftype, freq, q, gain in bands[:10]:
        filters.append(EqFilter(enabled=True, filter_type=ftype, freq_hz=freq, q=q, gain_db=gain))
    while len(filters) < 10:
        filters.append(EqFilter(enabled=False))
    return EqState(enabled=True, pre_gain_db=pre_gain, filters=filters).to_dict()


# Built-in EQ curve presets (compatible with ACPWorkbench style)
BUILTIN_EQ_PRESETS: dict[str, dict[str, Any]] = {
    "Harman (Pokój / In-Room)": _make_eq(
        -3.0,
        [
            ("LS", 105, 0.707, 3.0),
            ("HS", 6000, 0.707, -1.5),
        ],
    ),
    "Flat (Płaski)": _make_eq(0.0, []),
    "Bass Boost": _make_eq(
        -3.0,
        [
            ("LS", 85, 0.707, 4.5),
            ("PK", 55, 1.2, 2.0),
        ],
    ),
    "Loudness (Ciche słuchanie)": _make_eq(
        -4.0,
        [
            ("LS", 90, 0.707, 5.0),
            ("PK", 1000, 0.7, -1.5),
            ("HS", 8000, 0.707, 3.5),
        ],
    ),
    "Vocal / Dialog": _make_eq(
        -1.5,
        [
            ("HP", 60, 0.707, 0.0),
            ("PK", 250, 1.2, -2.0),
            ("PK", 1800, 1.0, 3.0),
            ("PK", 3500, 1.4, 2.5),
        ],
    ),
    "Pop": _make_eq(
        -2.5,
        [
            ("LS", 100, 0.707, 2.5),
            ("PK", 1000, 1.0, -1.0),
            ("PK", 3000, 1.2, 2.0),
            ("HS", 10000, 0.707, 2.5),
        ],
    ),
    "Rock": _make_eq(
        -3.0,
        [
            ("LS", 90, 0.707, 3.5),
            ("PK", 450, 1.1, -2.0),
            ("PK", 2500, 1.2, 2.5),
            ("HS", 8500, 0.707, 3.5),
        ],
    ),
    "Jazz": _make_eq(
        -2.0,
        [
            ("LS", 80, 0.707, 2.0),
            ("PK", 600, 1.0, 1.5),
            ("PK", 2200, 1.2, -1.0),
            ("HS", 9000, 0.707, 2.0),
        ],
    ),
    "Classic": _make_eq(
        -1.5,
        [
            ("LS", 70, 0.707, 1.5),
            ("PK", 350, 1.0, -1.0),
            ("HS", 7500, 0.707, 2.0),
        ],
    ),
    "Subwoofer LPF 80 Hz": _make_eq(
        0.0,
        [
            ("LP", 80, 0.707, 0.0),
            ("HP", 28, 0.707, 0.0),
        ],
    ),
    "Subwoofer LPF 110 Hz": _make_eq(
        0.0,
        [
            ("LP", 110, 0.707, 0.0),
            ("HP", 30, 0.707, 0.0),
        ],
    ),
}


def ensure_presets_dir() -> Path:
    PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    return PRESETS_DIR


def _slugify(name: str) -> str:
    slug = re.sub(r"[^\w\s-]", "", name.strip(), flags=re.UNICODE)
    slug = re.sub(r"[\s]+", "_", slug)
    return slug or "preset"


def list_user_presets() -> list[dict[str, Any]]:
    ensure_presets_dir()
    items: list[dict[str, Any]] = []
    for p in sorted(PRESETS_DIR.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            items.append(
                {
                    "name": data.get("preset_name") or p.stem,
                    "path": str(p),
                    "filename": p.name,
                }
            )
        except Exception:
            continue
    return items


def save_user_preset(name: str, full_state: dict[str, Any]) -> Path:
    ensure_presets_dir()
    payload = {
        "preset_name": name.strip(),
        "effects": full_state.get("effects", []),
    }
    path = PRESETS_DIR / f"{_slugify(name)}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_user_preset(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def delete_user_preset(path: str | Path) -> None:
    p = Path(path)
    if p.is_file():
        p.unlink()
