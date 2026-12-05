"""MVSilicon ACP / BP1048 binary protocol encoder and decoder."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any

FRAME_MAGIC_1 = 0xA5
FRAME_MAGIC_2 = 0x5A
FRAME_TERMINATOR = 0x16

CMD_SYSTEM_INFO = 0x00
CMD_CATALOG = 0x80
CMD_TAG = 0xFC
CMD_SAVE_FLASH = 0xFD

# Effect types from 0x80 catalog
TYPE_DRC = 0x0002
TYPE_EQ = 0x0004
TYPE_VIRTUAL_BASS = 0x000D
TYPE_GAIN = 0x000F
TYPE_DELAY = 0x0018
TYPE_EXCITER = 0x0019
TYPE_STEREO_WIDEN = 0x001C
TYPE_MV3D_PLUS = 0x001E
TYPE_USER_OUTPUT_MODE = 0x0065
TYPE_USER_PIN_FUNC = 0x0066

USER_EFFECT_TYPES = {TYPE_USER_OUTPUT_MODE, TYPE_USER_PIN_FUNC}

FILTER_TYPES: dict[int, str] = {
    0: "PK",
    1: "LS",
    2: "HS",
    3: "LP",
    4: "HP",
    5: "BP",
    6: "NH",
    7: "LO",
    8: "HO",
}
FILTER_TYPE_BY_NAME: dict[str, int] = {v: k for k, v in FILTER_TYPES.items()}


def build_frame(cmd_id: int, payload: bytes = b"") -> bytes:
    """Build a raw ACP protocol frame: A5 5A <id> <len> <payload> 16."""
    if len(payload) > 251:
        raise ValueError(f"Payload too large ({len(payload)} > 251)")
    return bytes([FRAME_MAGIC_1, FRAME_MAGIC_2, cmd_id & 0xFF, len(payload)]) + payload + bytes([FRAME_TERMINATOR])


def parse_frame(raw: bytes) -> tuple[int, bytes] | None:
    """Parse an ACP response frame (with or without leading 0x00 HID report ID)."""
    if not raw:
        return None
    data = raw
    if len(data) == 257 and data[0] == 0x00 and data[1] == FRAME_MAGIC_1 and data[2] == FRAME_MAGIC_2:
        data = data[1:]
    if len(data) < 5 or data[0] != FRAME_MAGIC_1 or data[1] != FRAME_MAGIC_2:
        return None
    cmd_id = data[2]
    plen = data[3]
    end_idx = 4 + plen
    if end_idx >= len(data):
        return None
    if data[end_idx] != FRAME_TERMINATOR:
        return None
    return cmd_id, data[4:end_idx]


def build_query_frame(effect_id: int) -> bytes:
    return build_frame(effect_id, b"")


def build_catalog_list_frame() -> bytes:
    return build_frame(CMD_CATALOG, bytes([0x00]))


def build_catalog_name_frame(index_1based: int) -> bytes:
    return build_frame(CMD_CATALOG, bytes([index_1based & 0xFF]))


def build_write_u16_frame(effect_id: int, selector: int, value: int) -> bytes:
    payload = bytes([selector & 0xFF]) + struct.pack("<H", value & 0xFFFF)
    return build_frame(effect_id, payload)


def build_write_s16_frame(effect_id: int, selector: int, value: int) -> bytes:
    payload = bytes([selector & 0xFF]) + struct.pack("<h", int(value))
    return build_frame(effect_id, payload)


def build_save_flash_frame() -> bytes:
    return build_frame(CMD_SAVE_FLASH, b"")


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

@dataclass
class CatalogEntry:
    index: int
    effect_id: int
    effect_type: int
    raw_name: str
    group: int
    name: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "effect_id": self.effect_id,
            "effect_id_hex": f"0x{self.effect_id:02X}",
            "effect_type": self.effect_type,
            "effect_type_hex": f"0x{self.effect_type:04X}",
            "raw_name": self.raw_name,
            "group": self.group,
            "name": self.name,
        }


def parse_catalog_list(payload: bytes) -> list[int]:
    if len(payload) < 2 or payload[0] != 0x00:
        raise ValueError(f"Invalid catalog list payload: {payload.hex()}")
    count = payload[1]
    if 2 + count * 2 > len(payload):
        raise ValueError(f"Truncated catalog list: count={count}, len={len(payload)}")
    return [struct.unpack_from("<H", payload, 2 + i * 2)[0] for i in range(count)]


def parse_catalog_name(payload: bytes) -> tuple[int, str, str]:
    raw = payload[1:] if len(payload) > 1 else b""
    text = raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    group = 0
    clean = text
    if ":" in text:
        prefix, rest = text.split(":", 1)
        if prefix.strip().isdigit():
            group = int(prefix.strip())
            clean = rest.strip()
    return group, clean, text


# ---------------------------------------------------------------------------
# EQ (type 0x0004) — 10-band Parametric EQ
# ---------------------------------------------------------------------------

@dataclass
class EqFilter:
    enabled: bool = False
    filter_type: str = "PK"
    freq_hz: int = 1000
    q: float = 0.707
    gain_db: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "type": self.filter_type,
            "freq_hz": int(self.freq_hz),
            "q": round(float(self.q), 4),
            "gain_db": round(float(self.gain_db), 2),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "EqFilter":
        ftype = str(d.get("type", "PK")).upper()
        if ftype not in FILTER_TYPE_BY_NAME:
            ftype = "PK"
        return cls(
            enabled=bool(d.get("enabled", False)),
            filter_type=ftype,
            freq_hz=max(10, min(24000, int(round(float(d.get("freq_hz", 1000)))))),
            q=max(0.05, min(30.0, float(d.get("q", 0.707)))),
            gain_db=max(-24.0, min(24.0, float(d.get("gain_db", 0.0)))),
        )


@dataclass
class EqState:
    enabled: bool = False
    pre_gain_db: float = 0.0
    filters: list[EqFilter] = field(default_factory=lambda: [EqFilter() for _ in range(10)])

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "pre_gain_db": round(float(self.pre_gain_db), 2),
            "active_count": sum(1 for f in self.filters if f.enabled),
            "filters": [f.to_dict() for f in self.filters],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "EqState":
        raw_filters = d.get("filters", [])
        filters = [EqFilter.from_dict(f) for f in raw_filters[:10]]
        while len(filters) < 10:
            filters.append(EqFilter())
        return cls(
            enabled=bool(d.get("enabled", True)),
            pre_gain_db=max(-24.0, min(12.0, float(d.get("pre_gain_db", 0.0)))),
            filters=filters,
        )


def decode_eq(payload: bytes) -> EqState:
    data = payload[1:] if len(payload) == 107 and payload[0] == 0xFF else payload
    if len(data) < 106:
        raise ValueError(f"EQ payload too short: {len(data)}")
    block_en, pre_gain_raw, _count = struct.unpack_from("<HhH", data, 0)
    filters: list[EqFilter] = []
    for i in range(10):
        fen, ftype, freq, q_raw, gain_raw = struct.unpack_from("<HHHHh", data, 6 + i * 10)
        filters.append(
            EqFilter(
                enabled=bool(fen),
                filter_type=FILTER_TYPES.get(ftype, "PK"),
                freq_hz=freq if freq > 0 else 1000,
                q=round(q_raw / 1024.0, 4) if q_raw > 0 else 0.707,
                gain_db=round(gain_raw / 256.0, 2),
            )
        )
    return EqState(
        enabled=bool(block_en),
        pre_gain_db=round(pre_gain_raw / 256.0, 2),
        filters=filters,
    )


def encode_eq_full_frame(effect_id: int, state: EqState) -> bytes:
    """Build full 106-byte EQ write frame: A5 5A <id> 6B FF <106B> 16."""
    buf = bytearray(107)
    buf[0] = 0xFF
    active_count = sum(1 for f in state.filters[:10] if f.enabled)
    pre_gain_raw = max(-32768, min(32767, int(round(state.pre_gain_db * 256.0))))
    struct.pack_into("<HhH", buf, 1, 1 if state.enabled else 0, pre_gain_raw, active_count)
    for i in range(10):
        f = state.filters[i] if i < len(state.filters) else EqFilter()
        ftype_id = FILTER_TYPE_BY_NAME.get(f.filter_type.upper(), 0)
        freq_hz = max(10, min(24000, int(round(f.freq_hz)))) if f.freq_hz > 0 else 1000
        q_raw = max(1, min(65535, int(round(f.q * 1024.0))))
        gain_raw = max(-32768, min(32767, int(round(f.gain_db * 256.0))))
        struct.pack_into(
            "<HHHHh",
            buf,
            7 + i * 10,
            1 if f.enabled else 0,
            ftype_id,
            freq_hz,
            q_raw,
            gain_raw,
        )
    return build_frame(effect_id, bytes(buf))


# ---------------------------------------------------------------------------
# Gain (type 0x000F) — Q4.12 linear gain
# ---------------------------------------------------------------------------

def q412_to_db(raw: int) -> float:
    if raw <= 0:
        return -72.0
    return round(20.0 * math.log10(raw / 4096.0), 2)


def db_to_q412(db: float) -> int:
    if db <= -72.0:
        return 0
    val = int(round(4096.0 * (10.0 ** (db / 20.0))))
    return max(0, min(65535, val))


def decode_gain(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) == 7 and payload[0] == 0xFF else payload
    if len(data) < 6:
        raise ValueError(f"Gain payload too short: {len(data)}")
    enabled, mute, gain_raw = struct.unpack_from("<HHH", data, 0)
    return {
        "enabled": bool(enabled),
        "mute": bool(mute),
        "gain_raw": gain_raw,
        "gain_db": q412_to_db(gain_raw),
    }


# ---------------------------------------------------------------------------
# Delay (type 0x0018)
# ---------------------------------------------------------------------------

def decode_delay(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) == 9 and payload[0] == 0xFF else payload
    if len(data) < 8:
        raise ValueError(f"Delay payload too short: {len(data)}")
    enabled, delay_l, delay_r, hq = struct.unpack_from("<HHHH", data, 0)
    return {
        "enabled": bool(enabled),
        "delay_l_ms": delay_l,
        "delay_r_ms": delay_r,
        "hq": bool(hq),
    }


# ---------------------------------------------------------------------------
# Virtual Bass (type 0x000D)
# ---------------------------------------------------------------------------

def decode_virtual_bass(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) in (7, 9) and payload[0] == 0xFF else payload
    if len(data) < 6:
        raise ValueError(f"Virtual bass payload too short: {len(data)}")
    enabled, cutoff, intensity = struct.unpack_from("<HHH", data, 0)
    enhanced = bool(struct.unpack_from("<H", data, 6)[0]) if len(data) >= 8 else False
    return {
        "enabled": bool(enabled),
        "cutoff_hz": cutoff,
        "intensity": intensity,
        "enhanced": enhanced,
    }


# ---------------------------------------------------------------------------
# Simple / Misc effects (MV3D Plus, Stereo Widen, Harmonic Exciter, DRC)
# ---------------------------------------------------------------------------

def decode_mv3d(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) == 5 and payload[0] == 0xFF else payload
    en, intensity = struct.unpack_from("<HH", data, 0)
    return {"enabled": bool(en), "intensity": intensity}


def decode_stereo_widen(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) == 5 and payload[0] == 0xFF else payload
    en, width = struct.unpack_from("<HH", data, 0)
    return {"enabled": bool(en), "width": width}


def decode_exciter(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) == 9 and payload[0] == 0xFF else payload
    en, f_cut, dry, wet = struct.unpack_from("<HHHH", data, 0)
    return {"enabled": bool(en), "f_cut_hz": f_cut, "dry": dry, "wet": wet}


def decode_drc_classic(payload: bytes) -> dict[str, Any]:
    data = payload[1:] if len(payload) == 39 and payload[0] == 0xFF else payload
    if len(data) < 38:
        raise ValueError(f"DRC payload too short: {len(data)}")
    en, xover, mode, q_lp, q_hp = struct.unpack_from("<HHHHH", data, 0)
    thresholds = list(struct.unpack_from("<hhh", data, 10))
    ratios = list(struct.unpack_from("<HHH", data, 16))
    attacks = list(struct.unpack_from("<HHH", data, 22))
    releases = list(struct.unpack_from("<HHH", data, 28))
    pregain_lo, pregain_hi = struct.unpack_from("<HH", data, 34)
    return {
        "enabled": bool(en),
        "crossover_hz": xover,
        "mode": mode,
        "q_lp": round(q_lp / 1024.0, 3),
        "q_hp": round(q_hp / 1024.0, 3),
        "thresholds_db": [round(t / 100.0, 2) for t in thresholds],
        "ratios": ratios,
        "attacks_ms": attacks,
        "releases_ms": releases,
        "pregain_lower_db": q412_to_db(pregain_lo),
        "pregain_upper_db": q412_to_db(pregain_hi),
    }


# ---------------------------------------------------------------------------
# Self-describing User / IO Extension Blocks (0x0065 Output Mode, 0x0066 PINs)
# ---------------------------------------------------------------------------

def parse_user_effect_descriptor(payload: bytes) -> dict[str, Any]:
    """Parse 0xF0 self-describing user effect (Output Mode, PIN GPIO1/KEY/SPDIF)."""
    if not payload or payload[0] != 0xF0:
        raise ValueError(f"Expected 0xF0 descriptor, got 0x{payload[0]:02X}" if payload else "Empty payload")
    enabled = bool(struct.unpack_from("<H", payload, 1)[0])
    nparams = payload[3]
    pos = 4
    params: list[dict[str, Any]] = []
    for idx in range(nparams):
        if pos >= len(payload):
            break
        nlen = payload[pos]
        pos += 1
        name = payload[pos : pos + nlen].decode("ascii", errors="replace").strip()
        pos += nlen
        wtype = payload[pos]
        pos += 1
        selector = idx + 1  # selector 0 is block enabled, 1..N are params
        if wtype == 1:  # select / dropdown
            ocnt = payload[pos]
            pos += 1
            options: list[str] = []
            for _ in range(ocnt):
                olen = payload[pos]
                pos += 1
                options.append(payload[pos : pos + olen].decode("ascii", errors="replace").strip())
                pos += olen
            val = struct.unpack_from("<H", payload, pos)[0]
            pos += 2
            params.append(
                {
                    "selector": selector,
                    "name": name,
                    "type": "select",
                    "options": options,
                    "value": val,
                    "value_label": options[val] if 0 <= val < len(options) else str(val),
                }
            )
        elif wtype == 0:  # bool / checkbox
            val = struct.unpack_from("<H", payload, pos)[0]
            pos += 2
            params.append(
                {
                    "selector": selector,
                    "name": name,
                    "type": "bool",
                    "value": bool(val),
                }
            )
        else:
            val = struct.unpack_from("<H", payload, pos)[0] if pos + 2 <= len(payload) else 0
            pos += 2
            params.append(
                {
                    "selector": selector,
                    "name": name,
                    "type": f"raw_{wtype}",
                    "value": val,
                }
            )
    return {"enabled": enabled, "params": params}


def update_user_effect_values(schema: dict[str, Any], ff_payload: bytes) -> dict[str, Any]:
    """Update a parsed 0xF0 descriptor with live values from an 0xFF readback."""
    if not ff_payload or ff_payload[0] != 0xFF:
        return schema
    data = ff_payload[1:]
    if len(data) < 2:
        return schema
    out = {
        "enabled": bool(struct.unpack_from("<H", data, 0)[0]),
        "params": [],
    }
    for i, p in enumerate(schema.get("params", [])):
        p_copy = dict(p)
        off = 2 + i * 2
        if off + 2 <= len(data):
            raw_val = struct.unpack_from("<H", data, off)[0]
            if p_copy["type"] == "bool":
                p_copy["value"] = bool(raw_val)
            else:
                p_copy["value"] = raw_val
                opts = p_copy.get("options", [])
                if 0 <= raw_val < len(opts):
                    p_copy["value_label"] = opts[raw_val]
        out["params"].append(p_copy)
    return out
