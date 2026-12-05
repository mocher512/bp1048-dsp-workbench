"""Platform-independent BP1048 / MVSilicon DSP controller backed by HidTransport."""

from __future__ import annotations

import threading
import time
from typing import Any

from . import protocol as proto
from .transport import DEFAULT_VID, HidTransport, create_default_transport


def list_devices(vid: int = DEFAULT_VID, transport: HidTransport | None = None) -> list[dict[str, Any]]:
    t = transport or create_default_transport()
    return [d.to_dict() for d in t.list_devices(vid)]


class ArylicDspDevice:
    """Thread-safe high-level controller for BP1048 / Arylic DSP (Desktop & Android)."""

    def __init__(
        self,
        path: bytes | str | None = None,
        vid: int = DEFAULT_VID,
        transport: HidTransport | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._transport: HidTransport = transport or create_default_transport()
        self._path = path
        self._vid = vid
        self.device_info: dict[str, Any] = {}
        self.catalog: list[proto.CatalogEntry] = []
        self._user_schemas: dict[int, dict[str, Any]] = {}

    @property
    def connected(self) -> bool:
        return self._transport.is_open

    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            return self._transport.diagnostics()

    def open(self) -> dict[str, Any]:
        with self._lock:
            self.close()
            desc = self._transport.open(path=self._path, vid=self._vid)
            self.device_info = desc.to_dict()
            self.discover_catalog()
            return self.device_info

    def close(self) -> None:
        with self._lock:
            self._transport.close()

    def _ensure_open(self) -> None:
        if not self._transport.is_open:
            self.open()

    def _reconnect_transport(self) -> None:
        try:
            self._transport.close()
        except Exception:
            pass
        time.sleep(0.08)
        desc = self._transport.open(path=self._path, vid=self._vid)
        self.device_info = desc.to_dict()

    def xfer(
        self,
        frame: bytes,
        expect_cmd: int | None = None,
        delay_s: float = 0.025,
        retries: int = 3,
    ) -> tuple[int, bytes]:
        """Send an ACP frame via HID Output Report and read back via HID GET_INPUT_REPORT."""
        with self._lock:
            self._ensure_open()
            last_err: Exception | None = None
            for attempt in range(retries):
                try:
                    self._transport.write_output_report(frame)
                    time.sleep(delay_s)
                    raw = self._transport.get_input_report(0x00, 256)
                    parsed = proto.parse_frame(raw)
                    if parsed is None:
                        time.sleep(0.03)
                        raw = self._transport.get_input_report(0x00, 256)
                        parsed = proto.parse_frame(raw)
                    if parsed is not None:
                        cmd, payload = parsed
                        if expect_cmd is None or cmd == expect_cmd:
                            return cmd, payload
                        last_err = IOError(f"Unexpected cmd 0x{cmd:02X}, expected 0x{expect_cmd:02X}")
                    else:
                        last_err = IOError(f"Invalid ACP response frame: {raw[:24].hex()}")
                except Exception as exc:
                    last_err = exc
                    if attempt < retries - 1:
                        try:
                            self._reconnect_transport()
                        except Exception:
                            time.sleep(0.08)
                    else:
                        time.sleep(0.05)
            raise RuntimeError(f"Błąd komunikacji HID po {retries} próbach: {last_err}")

    def send_only(self, frame: bytes, delay_s: float = 0.04, retries: int = 3) -> None:
        with self._lock:
            self._ensure_open()
            last_err: Exception | None = None
            for attempt in range(retries):
                try:
                    self._transport.write_output_report(frame)
                    time.sleep(delay_s)
                    return
                except Exception as exc:
                    last_err = exc
                    if attempt < retries - 1:
                        try:
                            self._reconnect_transport()
                        except Exception:
                            time.sleep(0.08)
            raise RuntimeError(f"Błąd zapisu HID po {retries} próbach: {last_err}")

    def get_system_info(self) -> dict[str, Any]:
        _, payload = self.xfer(proto.build_query_frame(proto.CMD_SYSTEM_INFO), expect_cmd=proto.CMD_SYSTEM_INFO)
        return {
            "raw_hex": payload.hex(),
            "bytes": list(payload),
        }

    def discover_catalog(self) -> list[proto.CatalogEntry]:
        with self._lock:
            _, list_payload = self.xfer(proto.build_catalog_list_frame(), expect_cmd=proto.CMD_CATALOG)
            types = proto.parse_catalog_list(list_payload)
            entries: list[proto.CatalogEntry] = []
            self._user_schemas.clear()
            for idx, etype in enumerate(types):
                eff_id = 0x81 + idx
                _, name_payload = self.xfer(proto.build_catalog_name_frame(idx + 1), expect_cmd=proto.CMD_CATALOG)
                group, clean_name, raw_name = proto.parse_catalog_name(name_payload)
                entries.append(
                    proto.CatalogEntry(
                        index=idx,
                        effect_id=eff_id,
                        effect_type=etype,
                        raw_name=raw_name,
                        group=group,
                        name=clean_name,
                    )
                )
                if etype in proto.USER_EFFECT_TYPES:
                    _, desc_payload = self.xfer(proto.build_query_frame(eff_id), expect_cmd=eff_id)
                    if desc_payload and desc_payload[0] == 0xF0:
                        self._user_schemas[eff_id] = proto.parse_user_effect_descriptor(desc_payload)
            self.catalog = entries
            return entries

    def find_effect(self, effect_id: int) -> proto.CatalogEntry:
        for e in self.catalog:
            if e.effect_id == effect_id:
                return e
        raise KeyError(f"Nie znaleziono efektu 0x{effect_id:02X}")

    def find_effect_by_name(self, query: str) -> proto.CatalogEntry:
        q = query.strip().lower()
        for e in self.catalog:
            if e.name.lower() == q or e.raw_name.lower() == q:
                return e
        for e in self.catalog:
            if q in e.name.lower() or q in e.raw_name.lower():
                return e
        raise KeyError(f"Nie znaleziono efektu pasującego do '{query}'")

    def read_effect(self, effect_id: int) -> dict[str, Any]:
        with self._lock:
            entry = self.find_effect(effect_id)
            _, payload = self.xfer(proto.build_query_frame(effect_id), expect_cmd=effect_id)
            etype = entry.effect_type
            if etype == proto.TYPE_EQ:
                return proto.decode_eq(payload).to_dict()
            if etype == proto.TYPE_GAIN:
                return proto.decode_gain(payload)
            if etype == proto.TYPE_DELAY:
                return proto.decode_delay(payload)
            if etype == proto.TYPE_VIRTUAL_BASS:
                return proto.decode_virtual_bass(payload)
            if etype == proto.TYPE_MV3D_PLUS:
                return proto.decode_mv3d(payload)
            if etype == proto.TYPE_STEREO_WIDEN:
                return proto.decode_stereo_widen(payload)
            if etype == proto.TYPE_EXCITER:
                return proto.decode_exciter(payload)
            if etype == proto.TYPE_DRC:
                return proto.decode_drc_classic(payload)
            if etype in proto.USER_EFFECT_TYPES:
                if payload and payload[0] == 0xF0:
                    parsed = proto.parse_user_effect_descriptor(payload)
                    self._user_schemas[effect_id] = parsed
                    return parsed
                if effect_id not in self._user_schemas:
                    self.xfer(proto.build_catalog_name_frame(entry.index + 1), expect_cmd=proto.CMD_CATALOG)
                    _, desc_payload = self.xfer(proto.build_query_frame(effect_id), expect_cmd=effect_id)
                    if desc_payload and desc_payload[0] == 0xF0:
                        self._user_schemas[effect_id] = proto.parse_user_effect_descriptor(desc_payload)
                        return self._user_schemas[effect_id]
                schema = self._user_schemas.get(effect_id, {"enabled": False, "params": []})
                return proto.update_user_effect_values(schema, payload)
            return {"raw_hex": payload.hex()}

    def read_all(self) -> dict[str, Any]:
        with self._lock:
            if not self.catalog:
                self.discover_catalog()
            effects = []
            for entry in self.catalog:
                state = self.read_effect(entry.effect_id)
                effects.append({**entry.to_dict(), "state": state})
            return {
                "device": self.device_info,
                "system": self.get_system_info(),
                "effects": effects,
            }

    def write_eq(self, effect_id: int, eq_state: proto.EqState) -> dict[str, Any]:
        with self._lock:
            entry = self.find_effect(effect_id)
            if entry.effect_type != proto.TYPE_EQ:
                raise ValueError(f"Efekt 0x{effect_id:02X} ({entry.name}) nie jest blokiem EQ")
            frame = proto.encode_eq_full_frame(effect_id, eq_state)
            self.send_only(frame, delay_s=0.05)
            return self.read_effect(effect_id)

    def write_param_u16(self, effect_id: int, selector: int, value: int) -> dict[str, Any]:
        with self._lock:
            frame = proto.build_write_u16_frame(effect_id, selector, value)
            self.send_only(frame, delay_s=0.035)
            return self.read_effect(effect_id)

    def write_gain(self, effect_id: int, enabled: bool, mute: bool, gain_db: float) -> dict[str, Any]:
        with self._lock:
            self.send_only(proto.build_write_u16_frame(effect_id, 0, 1 if enabled else 0), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 1, 1 if mute else 0), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 2, proto.db_to_q412(gain_db)), delay_s=0.035)
            return self.read_effect(effect_id)

    def write_delay(self, effect_id: int, enabled: bool, delay_l_ms: int, delay_r_ms: int, hq: bool) -> dict[str, Any]:
        with self._lock:
            self.send_only(proto.build_write_u16_frame(effect_id, 0, 1 if enabled else 0), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 1, max(0, min(500, int(delay_l_ms)))), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 2, max(0, min(500, int(delay_r_ms)))), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 3, 1 if hq else 0), delay_s=0.035)
            return self.read_effect(effect_id)

    def write_virtual_bass(self, effect_id: int, enabled: bool, cutoff_hz: int, intensity: int, enhanced: bool) -> dict[str, Any]:
        with self._lock:
            self.send_only(proto.build_write_u16_frame(effect_id, 0, 1 if enabled else 0), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 1, max(30, min(300, int(cutoff_hz)))), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 2, max(0, min(100, int(intensity)))), delay_s=0.025)
            self.send_only(proto.build_write_u16_frame(effect_id, 3, 1 if enhanced else 0), delay_s=0.035)
            return self.read_effect(effect_id)

    def write_user_effect(self, effect_id: int, enabled: bool, param_values: dict[int, int]) -> dict[str, Any]:
        with self._lock:
            self.send_only(proto.build_write_u16_frame(effect_id, 0, 1 if enabled else 0), delay_s=0.03)
            for selector, val in sorted(param_values.items()):
                self.send_only(proto.build_write_u16_frame(effect_id, int(selector), int(val)), delay_s=0.035)
            return self.read_effect(effect_id)

    def apply_effects_snapshot(self, effects: list[dict[str, Any]]) -> int:
        """Apply EQ, Gain, Delay, Virtual Bass and User I/O blocks from a preset/backup snapshot."""
        with self._lock:
            restored = 0
            for item in effects:
                eid = int(item["effect_id"])
                etype = int(item["effect_type"])
                st = item.get("state", {})
                if etype == proto.TYPE_EQ:
                    self.write_eq(eid, proto.EqState.from_dict(st))
                    restored += 1
                elif etype == proto.TYPE_GAIN:
                    self.write_gain(eid, st.get("enabled", False), False, st.get("gain_db", 0.0))
                    restored += 1
                elif etype == proto.TYPE_DELAY:
                    self.write_delay(eid, st.get("enabled", False), st.get("delay_l_ms", 0), st.get("delay_r_ms", 0), st.get("hq", True))
                    restored += 1
                elif etype == proto.TYPE_VIRTUAL_BASS:
                    self.write_virtual_bass(eid, st.get("enabled", False), st.get("cutoff_hz", 50), st.get("intensity", 30), st.get("enhanced", False))
                    restored += 1
                elif etype in proto.USER_EFFECT_TYPES:
                    pmap = {
                        int(p["selector"]): (int(p["value"]) if p["type"] != "bool" else (1 if p["value"] else 0))
                        for p in st.get("params", [])
                    }
                    self.write_user_effect(eid, st.get("enabled", True), pmap)
                    restored += 1
            return restored

    def save_to_flash(self) -> dict[str, Any]:
        with self._lock:
            frame = proto.build_save_flash_frame()
            try:
                cmd, payload = self.xfer(frame, expect_cmd=proto.CMD_SAVE_FLASH, delay_s=0.25, retries=2)
                return {"ok": True, "cmd": f"0x{cmd:02X}", "payload": payload.hex()}
            except Exception:
                time.sleep(0.3)
                return {"ok": True, "note": "Wysłano komendę zapisu do Flash (0xFD)."}
