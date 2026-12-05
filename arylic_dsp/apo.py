"""Equalizer APO (.txt) parser and exporter (compatible with REW, AutoEQ, Peace, etc.)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .protocol import EqFilter, EqState

# Map Equalizer APO filter type tokens -> MVSilicon BP1048 filter codes
APO_TYPE_MAP: dict[str, str] = {
    "PK": "PK",
    "PEQ": "PK",
    "LS": "LS",
    "LSC": "LS",
    "LSQ": "LS",
    "HS": "HS",
    "HSC": "HS",
    "HSQ": "HS",
    "LP": "LP",
    "LPQ": "LP",
    "HP": "HP",
    "HPQ": "HP",
    "BP": "BP",
    "NO": "NH",
    "NH": "NH",
}

RE_PREAMP = re.compile(r"^\s*Preamp\s*:\s*([+-]?\d+(?:\.\d+)?)\s*dB", re.IGNORECASE)
RE_CHANNEL = re.compile(r"^\s*Channel\s*:\s*(.+)$", re.IGNORECASE)
RE_FILTER = re.compile(
    r"^\s*Filter(?:\s+\d+)?\s*:\s*(ON|OFF)\s+([A-Z]+)\s+"
    r"(?:Fc\s+(\d+(?:\.\d+)?)\s*Hz)?"
    r"(?:\s*Gain\s+([+-]?\d+(?:\.\d+)?)\s*dB)?"
    r"(?:\s*(?:Q|BW\s+Oct)\s+(\d+(?:\.\d+)?))?",
    re.IGNORECASE,
)


@dataclass
class ApoChannelResult:
    channel: str
    preamp_db: float = 0.0
    filters: list[EqFilter] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_eq_state(self) -> EqState:
        padded = list(self.filters[:10])
        while len(padded) < 10:
            padded.append(EqFilter(enabled=False))
        return EqState(
            enabled=True,
            pre_gain_db=max(-24.0, min(12.0, self.preamp_db)),
            filters=padded,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "preamp_db": round(self.preamp_db, 2),
            "filter_count": len(self.filters),
            "truncated": max(0, len(self.filters) - 10),
            "warnings": self.warnings,
            "all_filters": [f.to_dict() for f in self.filters],
            "eq_state": self.to_eq_state().to_dict(),
        }


def parse_apo_text(text: str) -> dict[str, Any]:
    """Parse an Equalizer APO config file into per-channel EQ states.

    Supports single-channel files (channel 'ALL') as well as multi-channel files
    containing `Channel: L` and `Channel: R` sections.
    """
    channels: dict[str, ApoChannelResult] = {}
    current_ch = "ALL"

    def get_ch(name: str) -> ApoChannelResult:
        if name not in channels:
            channels[name] = ApoChannelResult(channel=name)
        return channels[name]

    global_warnings: list[str] = []

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue

        m_ch = RE_CHANNEL.match(line)
        if m_ch:
            ch_tokens = m_ch.group(1).strip().upper().split()
            if ch_tokens == ["L"] or ch_tokens == ["LEFT"]:
                current_ch = "L"
            elif ch_tokens == ["R"] or ch_tokens == ["RIGHT"]:
                current_ch = "R"
            elif ch_tokens in (["L", "R"], ["R", "L"], ["ALL"], ["LR"]):
                current_ch = "ALL"
            else:
                current_ch = "_".join(ch_tokens)
            get_ch(current_ch)
            continue

        m_pre = RE_PREAMP.match(line)
        if m_pre:
            ch = get_ch(current_ch)
            ch.preamp_db += float(m_pre.group(1))
            continue

        m_flt = RE_FILTER.match(line)
        if m_flt:
            on_off, raw_type, fc_str, gain_str, q_str = m_flt.groups()
            enabled = on_off.upper() == "ON"
            raw_type_u = raw_type.upper()
            if raw_type_u == "NONE":
                continue
            mapped = APO_TYPE_MAP.get(raw_type_u)
            ch = get_ch(current_ch)
            if mapped is None:
                ch.warnings.append(f"Linia {lineno}: nieobsługiwany typ filtra '{raw_type_u}' (pominięto)")
                continue
            if fc_str is None:
                ch.warnings.append(f"Linia {lineno}: brak częstotliwości Fc (pominięto)")
                continue

            freq_hz = max(10, min(24000, int(round(float(fc_str)))))
            gain_db = float(gain_str) if gain_str is not None else 0.0
            q_val = float(q_str) if q_str is not None else 0.707

            # Handle BW Oct if present instead of Q
            if "BW OCT" in line.upper() and q_str is not None and q_val > 0:
                import math
                bw = q_val
                q_val = math.sqrt(2.0 ** bw) / (2.0 ** bw - 1.0)

            ch.filters.append(
                EqFilter(
                    enabled=enabled,
                    filter_type=mapped,
                    freq_hz=freq_hz,
                    q=max(0.05, min(30.0, q_val)),
                    gain_db=max(-24.0, min(24.0, gain_db)),
                )
            )
            continue

        # Warn only on non-trivial unrecognized directives
        if ":" in line and not line.lower().startswith(("device", "include", "stage", "copy", "graphic")):
            global_warnings.append(f"Linia {lineno}: pominięto nieobsługiwaną dyrektywę '{line[:60]}'")

    for ch in channels.values():
        if len(ch.filters) > 10:
            ch.warnings.append(
                f"Kanał {ch.channel} ma {len(ch.filters)} filtrów — DSP BP1048 obsługuje maks. 10 pasm (użyto pierwszych 10)."
            )

    if not channels:
        channels["ALL"] = ApoChannelResult(channel="ALL", warnings=["Nie znaleziono żadnych filtrów w pliku."])

    return {
        "channels": {k: v.to_dict() for k, v in channels.items()},
        "warnings": global_warnings,
    }


def export_apo_text(state: EqState, title: str = "Arylic DSP EQ", channel: str | None = None) -> str:
    """Export a single EqState to Equalizer APO .txt format."""
    lines = [f"# {title}"]
    if channel:
        lines.append(f"Channel: {channel}")
    if abs(state.pre_gain_db) >= 0.01:
        lines.append(f"Preamp: {state.pre_gain_db:+.2f} dB")
    for idx, f in enumerate(state.filters, start=1):
        status = "ON" if f.enabled else "OFF"
        ftype = f.filter_type.upper()
        if ftype == "NH":
            ftype = "NO"
        if ftype in ("LP", "HP"):
            lines.append(f"Filter {idx}: {status} {ftype}Q Fc {int(f.freq_hz)} Hz Q {f.q:.3f}")
        elif ftype in ("LS", "HS"):
            lines.append(f"Filter {idx}: {status} {ftype}C Fc {int(f.freq_hz)} Hz Gain {f.gain_db:+.2f} dB Q {f.q:.3f}")
        else:
            lines.append(f"Filter {idx}: {status} {ftype} Fc {int(f.freq_hz)} Hz Gain {f.gain_db:+.2f} dB Q {f.q:.3f}")
    return "\n".join(lines) + "\n"


def export_combined_apo_text(
    left_state: EqState | None,
    right_state: EqState | None,
    gains: list[dict[str, Any]] | None = None,
    main_state: EqState | None = None,
) -> str:
    """Export both Left and Right EQ channels plus Gain blocks into one Equalizer APO .txt file."""
    lines: list[str] = [
        "# Arylic DSP Workbench — Pełny eksport Equalizer APO (L + R + Gainy)",
        "",
    ]

    global_preamp = 0.0
    if gains:
        lines.append("# === Gainy DSP ===")
        for g in gains:
            name = g.get("name", "Gain")
            st = g.get("state", {})
            en = bool(st.get("enabled", False))
            mute = bool(st.get("mute", False))
            gdb = float(st.get("gain_db", 0.0))
            status = "MUTE" if mute else ("ON" if en else "OFF")
            lines.append(f"# {name}: {status}, {gdb:+.2f} dB")
            if en and not mute and name.lower() in ("pre gain", "post gain"):
                global_preamp += gdb
        if abs(global_preamp) >= 0.01:
            lines.append(f"Channel: L R")
            lines.append(f"Preamp: {global_preamp:+.2f} dB")
        lines.append("")

    if main_state is not None and main_state.enabled and any(f.enabled for f in main_state.filters):
        lines.append(export_apo_text(main_state, title="Main EQ (oba kanały)", channel="L R").rstrip())
        lines.append("")

    if left_state is not None:
        lines.append(export_apo_text(left_state, title="Left Channel EQ", channel="L").rstrip())
        lines.append("")

    if right_state is not None:
        lines.append(export_apo_text(right_state, title="Right Channel EQ", channel="R").rstrip())
        lines.append("")

    return "\n".join(lines)

