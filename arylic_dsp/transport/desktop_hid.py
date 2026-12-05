"""Desktop USB HID transport (Windows & Linux) backed by hidapi."""

from __future__ import annotations

from typing import Any

from .base import (
    DEFAULT_VID,
    HID_REPORT_SIZE,
    KNOWN_PIDS,
    VENDOR_USAGE_PAGE,
    DeviceDescriptor,
    HidTransport,
)


class DesktopHidTransport(HidTransport):
    """Direct USB HID transport for Windows and Linux via cython-hidapi."""

    def __init__(self) -> None:
        self._dev: Any = None
        self._current: DeviceDescriptor | None = None

    @staticmethod
    def _import_hid() -> Any:
        import hid  # Lazy import so Android builds never require hidapi
        return hid

    @property
    def is_open(self) -> bool:
        return self._dev is not None

    def list_devices(self, vid: int = DEFAULT_VID) -> list[DeviceDescriptor]:
        hid = self._import_hid()
        candidates: list[DeviceDescriptor] = []
        for d in hid.enumerate(vid, 0):
            usage_page = d.get("usage_page", 0)
            iface = d.get("interface_number", -1)
            if usage_page == 0x0C:
                continue  # Skip HID Consumer Control
            is_vendor_page = usage_page == VENDOR_USAGE_PAGE
            is_known_iface = iface in (0, 3, 4)
            if is_vendor_page or is_known_iface:
                raw_path = d["path"]
                path_str = raw_path.decode("utf-8", errors="replace") if isinstance(raw_path, bytes) else str(raw_path)
                candidates.append(
                    DeviceDescriptor(
                        path=path_str,
                        raw_path=raw_path,
                        vendor_id=d["vendor_id"],
                        product_id=d["product_id"],
                        manufacturer=d.get("manufacturer_string") or "",
                        product=d.get("product_string") or "",
                        serial=d.get("serial_number") or "",
                        interface_number=iface,
                        usage_page=usage_page,
                        usage=d.get("usage", 0),
                        transport="desktop-hidapi",
                    )
                )

        candidates.sort(
            key=lambda x: (
                0 if x.usage_page == VENDOR_USAGE_PAGE else 1,
                0 if x.product_id in KNOWN_PIDS else 1,
                x.interface_number,
            )
        )
        return candidates

    def open(self, path: bytes | str | None = None, vid: int = DEFAULT_VID) -> DeviceDescriptor:
        self.close()
        devs = self.list_devices(vid)
        if not devs:
            raise RuntimeError(
                "Nie znaleziono urządzenia BP1048 / Arylic (VID 0x8888). "
                "Sprawdź kabel USB (musi przesyłać dane) oraz reguły udev na Linuxie."
            )
        chosen = devs[0]
        if path is not None:
            target_b = path.encode("utf-8") if isinstance(path, str) else path
            for d in devs:
                if d.raw_path == target_b or d.path == path:
                    chosen = d
                    break

        hid = self._import_hid()
        dev = hid.device()
        dev.open_path(chosen.raw_path)
        self._dev = dev
        self._current = chosen
        return chosen

    def close(self) -> None:
        if self._dev is not None:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None
            self._current = None

    def write_output_report(self, frame_256: bytes) -> int:
        if self._dev is None:
            raise IOError("Urządzenie HID nie jest otwarte")
        padded = frame_256[:HID_REPORT_SIZE].ljust(HID_REPORT_SIZE, b"\x00")
        # hidapi expects leading Report ID 0x00 (257 bytes total)
        written = self._dev.write(bytes([0x00]) + padded)
        if written <= 0:
            raise IOError(f"HID write returned {written}")
        return int(written)

    def get_input_report(self, report_id: int = 0x00, length: int = HID_REPORT_SIZE) -> bytes:
        if self._dev is None:
            raise IOError("Urządzenie HID nie jest otwarte")
        raw = bytes(self._dev.get_input_report(report_id, length + 1))
        if len(raw) == length + 1 and raw[0] == report_id:
            return raw[1:]
        return raw
