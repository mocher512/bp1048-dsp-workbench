"""Cross-platform (Windows + Linux) USB HID transport for MVSilicon / Arylic BP1048."""

from __future__ import annotations

import threading
import time
from typing import Any

import hid

from . import protocol as proto

DEFAULT_VID = 0x8888
KNOWN_PIDS = (0x1717, 0x1719, 0x171E)
VENDOR_USAGE_PAGE = 0xFF00


def list_devices(vid: int = DEFAULT_VID) -> list[dict[str, Any]]:
    """Return candidate MVSilicon / Arylic vendor HID interfaces."""
    candidates: list[dict[str, Any]] = []
    for d in hid.enumerate(vid, 0):
        # Prefer vendor-defined HID interface (usage_page 0xFF00 or interface_number >= 3)
        is_vendor_page = d.get("usage_page", 0) == VENDOR_USAGE_PAGE
        is_known_iface = d.get("interface_number", -1) in (0, 3, 4)
        if is_vendor_page or is_known_iface:
            # Skip consumer control (usage_page == 0x0C)
            if d.get("usage_page", 0) == 0x0C:
                continue
            candidates.append(
                {
                    "path": d["path"].decode("utf-8", errors="replace")
                    if isinstance(d["path"], bytes)
                    else str(d["path"]),
                    "raw_path": d["path"],
                    "vendor_id": d["vendor_id"],
                    "product_id": d["product_id"],
                    "manufacturer": d.get("manufacturer_string") or "",
                    "product": d.get("product_string") or "",
                    "serial": d.get("serial_number") or "",
                    "interface_number": d.get("interface_number", -1),
                    "usage_page": d.get("usage_page", 0),
                    "usage": d.get("usage", 0),
                }
            )
    # Sort so usage_page 0xFF00 and known PIDs come first
    candidates.sort(
        key=lambda x: (
            0 if x["usage_page"] == VENDOR_USAGE_PAGE else 1,
            0 if x["product_id"] in KNOWN_PIDS else 1,
            x["interface_number"],
        )
    )
    return candidates


class ArylicDspDevice:
    """Thread-safe high-level controller for Arylic / MVSilicon BP1048 DSP."""

    def __init__(self, path: bytes | str | None = None, vid: int = DEFAULT_VID):
        self._lock = threading.RLock()
        self._dev: hid.device | None = None
        self._path = path
        self._vid = vid
        self.device_info: dict[str, Any] = {}
        self.catalog: list[proto.CatalogEntry] = []
        self._user_schemas: dict[int, dict[str, Any]] = {}

    @property
    def connected(self) -> bool:
        return self._dev is not None

    def open(self) -> dict[str, Any]:
        with self._lock:
            self.close()
            devs = list_devices(self._vid)
            if not devs:
                raise RuntimeError(
                    "Nie znaleziono urządzenia Arylic / MVSilicon (VID 0x8888). "
                    "Sprawdź kabel USB (musi przesyłać dane) oraz uprawnienia udev na Linuxie."
                )
            chosen = devs[0]
            if self._path is not None:
                target = self._path.encode("utf-8") if isinstance(self._path, str) else self._path
                for d in devs:
                    if d["raw_path"] == target or d["path"] == self._path:
                        chosen = d
                        break

            dev = hid.device()
            dev.open_path(chosen["raw_path"])
            self._dev = dev
            self.device_info = {k: v for k, v in chosen.items() if k != "raw_path"}
            self.discover_catalog()
            return self.device_info

    def close(self) -> None:
        with self._lock:
            if self._dev is not None:
                try:
                    self._dev.close()
                except Exception:
                    pass
                self._dev = None

    def _ensure_open(self) -> hid.device:
        if self._dev is None:
            self.open()
        assert self._dev is not None
        return self._dev

    def xfer(self, frame: bytes, expect_cmd: int | None = None, delay_s: float = 0.025, retries: int = 3) -> tuple[int, bytes]:
        """Send an ACP frame via HID Output Report and read back via HID GET_INPUT_REPORT."""
        with self._lock:
            dev = self._ensure_open()
            buf = bytes([0x00]) + frame + bytes(256 - len(frame))
            last_err: Exception | None = None
            for attempt in range(retries):
                try:
                    written = dev.write(buf)
                    if written <= 0:
                        raise IOError(f"HID write returned {written}")
                    time.sleep(delay_s)
                    raw = bytes(dev.get_input_report(0x00, 257))
                    parsed = proto.parse_frame(raw)
                    if parsed is None:
                        # Retry once more after a short wait
                        time.sleep(0.03)
                        raw = bytes(dev.get_input_report(0x00, 257))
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
                    time.sleep(0.05)
            raise RuntimeError(f"Błąd komunikacji HID po {retries} próbach: {last_err}")

    def send_only(self, frame: bytes, delay_s: float = 0.04) -> None:
        """Send a command that may not return a response (or where we don't need readback)."""
        with self._lock:
            dev = self._ensure_open()
            buf = bytes([0x00]) + frame + bytes(256 - len(frame))
            written = dev.write(buf)
            if written <= 0:
                raise IOError(f"HID write returned {written}")
            time.sleep(delay_s)

    def get_system_info(self) -> dict[str, Any]:
        _, payload = self.xfer(proto.build_query_frame(proto.CMD_SYSTEM_INFO), expect_cmd=proto.CMD_SYSTEM_INFO)
        return {
            "raw_hex": payload.hex(),
            "bytes": list(payload),
        }

    def discover_catalog(self) -> list[proto.CatalogEntry]:
        """Discover all DSP effects and UI schemas for User/IO blocks."""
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
                # For user/IO blocks (0x0065 / 0x0066), querying immediately after 0x80 returns 0xF0 schema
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

    def save_to_flash(self) -> dict[str, Any]:
        """Persist current DSP and I/O configuration to the device's internal flash."""
        with self._lock:
            frame = proto.build_save_flash_frame()
            try:
                cmd, payload = self.xfer(frame, expect_cmd=proto.CMD_SAVE_FLASH, delay_s=0.25, retries=2)
                return {"ok": True, "cmd": f"0x{cmd:02X}", "payload": payload.hex()}
            except Exception:
                # Some firmware versions do not send a response frame on 0xFD
                time.sleep(0.3)
                return {"ok": True, "note": "Wysłano komendę zapisu do Flash (0xFD)."}
