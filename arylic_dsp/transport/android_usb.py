"""Android USB Host API transport via PyJNIus (direct USB-C / OTG without root or ADB).

Uses USB HID Class Control Transfers matching MVSilicon BP1048 firmware:
  SET_REPORT (Output): bmRequestType=0x21, bRequest=0x09, wValue=0x0200, wIndex=iface
  GET_REPORT (Input):  bmRequestType=0xA1, bRequest=0x01, wValue=0x0100, wIndex=iface
"""

from __future__ import annotations

import time
from typing import Any

from .base import (
    DEFAULT_VID,
    HID_REPORT_SIZE,
    KNOWN_PIDS,
    DeviceDescriptor,
    HidTransport,
)

USB_CLASS_HID = 3
HID_REQ_GET_REPORT = 0x01
HID_REQ_SET_REPORT = 0x09
HID_RT_TYPE_OUT = 0x21  # Host-to-device | Class | Interface
HID_RT_TYPE_IN = 0xA1   # Device-to-host | Class | Interface
HID_REPORT_TYPE_INPUT = 0x0100
HID_REPORT_TYPE_OUTPUT = 0x0200
ACTION_USB_PERMISSION = "com.bp1048.dspworkbench.USB_PERMISSION"


class AndroidUsbHidTransport(HidTransport):
    """Android USB Host HID transport backed by android.hardware.usb via PyJNIus."""

    def __init__(self, timeout_ms: int = 1000) -> None:
        self._timeout_ms = timeout_ms
        self._conn: Any = None
        self._iface: Any = None
        self._iface_num: int = -1
        self._usb_dev: Any = None
        self._current: DeviceDescriptor | None = None

    @staticmethod
    def _get_context_and_manager() -> tuple[Any, Any]:
        import os
        from jnius import autoclass

        Context = autoclass("android.content.Context")
        activity = None

        # 1. Official Flet Android way: MAIN_ACTIVITY_HOST_CLASS_NAME env var
        host_cls_name = os.getenv("MAIN_ACTIVITY_HOST_CLASS_NAME")
        if host_cls_name:
            try:
                host_cls = autoclass(host_cls_name)
                activity = getattr(host_cls, "mActivity", None)
            except Exception:
                activity = None

        # 2. Fallback: ActivityThread.currentApplication()
        if activity is None:
            try:
                ActivityThread = autoclass("android.app.ActivityThread")
                activity = ActivityThread.currentApplication()
            except Exception:
                activity = None

        if activity is None:
            raise RuntimeError(
                f"Nie udało się pobrać Android Activity/Context (MAIN_ACTIVITY_HOST_CLASS_NAME={host_cls_name!r})."
            )

        usb_manager = activity.getSystemService(Context.USB_SERVICE)
        if usb_manager is None:
            raise RuntimeError("Android UsbManager (Context.USB_SERVICE) zwrócił None.")
        return activity, usb_manager

    @property
    def is_open(self) -> bool:
        return self._conn is not None

    def _find_hid_interface(self, usb_dev: Any) -> tuple[Any, int]:
        count = int(usb_dev.getInterfaceCount())
        hid_ifaces: list[tuple[Any, int]] = []
        for idx in range(count):
            iface = usb_dev.getInterface(idx)
            if int(iface.getInterfaceClass()) == USB_CLASS_HID:
                hid_ifaces.append((iface, int(iface.getId())))
        if not hid_ifaces:
            raise RuntimeError("Urządzenie USB nie posiada interfejsu HID (klasa 3).")
        # Prefer interface 3 or 4 (BP1048 vendor HID; interface 2 is usually Consumer Control)
        for iface, iface_id in hid_ifaces:
            if iface_id in (3, 4):
                return iface, iface_id
        # Fallback: last HID interface (vendor HID is enumerated after Consumer Control)
        return hid_ifaces[-1]

    def list_devices(self, vid: int = DEFAULT_VID) -> list[DeviceDescriptor]:
        try:
            _ctx, usb_mgr = self._get_context_and_manager()
        except Exception:
            return []

        dev_map = usb_mgr.getDeviceList()
        it = dev_map.values().iterator()
        results: list[DeviceDescriptor] = []
        while it.hasNext():
            dev = it.next()
            dev_vid = int(dev.getVendorId())
            dev_pid = int(dev.getProductId())
            if vid and dev_vid != vid:
                continue
            try:
                _, iface_num = self._find_hid_interface(dev)
            except Exception:
                iface_num = -1
            results.append(
                DeviceDescriptor(
                    path=str(dev.getDeviceName()),
                    raw_path=dev,
                    vendor_id=dev_vid,
                    product_id=dev_pid,
                    manufacturer=str(dev.getManufacturerName() or ""),
                    product=str(dev.getProductName() or ""),
                    serial="",
                    interface_number=iface_num,
                    transport="android-usb-host",
                )
            )
        results.sort(key=lambda x: (0 if x.product_id in KNOWN_PIDS else 1, x.interface_number))
        return results

    def _ensure_permission(self, ctx: Any, usb_mgr: Any, usb_dev: Any, wait_s: float = 12.0) -> None:
        if usb_mgr.hasPermission(usb_dev):
            return
        from jnius import autoclass

        Intent = autoclass("android.content.Intent")
        PendingIntent = autoclass("android.app.PendingIntent")
        BuildVersion = autoclass("android.os.Build$VERSION")

        intent = Intent(ACTION_USB_PERMISSION)
        intent.setPackage(ctx.getPackageName())
        flags = 0
        if int(BuildVersion.SDK_INT) >= 31:
            flags = PendingIntent.FLAG_MUTABLE
        pi = PendingIntent.getBroadcast(ctx, 0, intent, flags)
        usb_mgr.requestPermission(usb_dev, pi)

        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if usb_mgr.hasPermission(usb_dev):
                return
            time.sleep(0.2)
        raise PermissionError(
            "Brak uprawnień USB na Androidzie. Zaakceptuj okno systemowe dostępu do urządzenia USB i kliknij Odśwież."
        )

    def open(self, path: bytes | str | None = None, vid: int = DEFAULT_VID) -> DeviceDescriptor:
        self.close()
        ctx, usb_mgr = self._get_context_and_manager()
        devs = self.list_devices(vid)
        if not devs:
            raise RuntimeError(
                "Nie znaleziono urządzenia BP1048 / Arylic przez USB OTG (VID 0x8888). "
                "Sprawdź przejściówkę USB-C OTG i zasilanie wzmacniacza."
            )
        chosen = devs[0]
        if path is not None:
            for d in devs:
                if d.path == str(path):
                    chosen = d
                    break

        usb_dev = chosen.raw_path
        self._ensure_permission(ctx, usb_mgr, usb_dev)
        iface, iface_num = self._find_hid_interface(usb_dev)
        conn = usb_mgr.openDevice(usb_dev)
        if conn is None:
            raise IOError("UsbManager.openDevice() zwróciło None.")
        if not conn.claimInterface(iface, True):
            conn.close()
            raise IOError(f"Nie udało się zająć interfejsu USB HID #{iface_num}.")

        self._conn = conn
        self._iface = iface
        self._iface_num = iface_num
        self._usb_dev = usb_dev
        self._current = chosen
        return chosen

    def close(self) -> None:
        if self._conn is not None:
            try:
                if self._iface is not None:
                    self._conn.releaseInterface(self._iface)
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None
        self._iface = None
        self._iface_num = -1
        self._usb_dev = None
        self._current = None

    def write_output_report(self, frame_256: bytes) -> int:
        if self._conn is None:
            raise IOError("Połączenie Android USB nie jest otwarte")
        padded = bytearray(frame_256[:HID_REPORT_SIZE].ljust(HID_REPORT_SIZE, b"\x00"))
        n = int(
            self._conn.controlTransfer(
                HID_RT_TYPE_OUT,
                HID_REQ_SET_REPORT,
                HID_REPORT_TYPE_OUTPUT | 0x00,
                self._iface_num,
                padded,
                HID_REPORT_SIZE,
                self._timeout_ms,
            )
        )
        if n < 0:
            raise IOError(f"Android USB SET_REPORT failed (rc={n})")
        return n

    def get_input_report(self, report_id: int = 0x00, length: int = HID_REPORT_SIZE) -> bytes:
        if self._conn is None:
            raise IOError("Połączenie Android USB nie jest otwarte")
        buf = bytearray(length)
        n = int(
            self._conn.controlTransfer(
                HID_RT_TYPE_IN,
                HID_REQ_GET_REPORT,
                HID_REPORT_TYPE_INPUT | (report_id & 0xFF),
                self._iface_num,
                buf,
                length,
                self._timeout_ms,
            )
        )
        if n < 0:
            raise IOError(f"Android USB GET_REPORT failed (rc={n})")
        return bytes(buf[:n])

    def diagnostics(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "transport": "AndroidUsbHidTransport",
            "is_open": self.is_open,
            "claimed_interface": self._iface_num,
            "all_usb_devices": [],
        }
        try:
            _ctx, usb_mgr = self._get_context_and_manager()
            dev_map = usb_mgr.getDeviceList()
            it = dev_map.values().iterator()
            while it.hasNext():
                dev = it.next()
                ifaces = []
                for idx in range(int(dev.getInterfaceCount())):
                    ifc = dev.getInterface(idx)
                    ifaces.append(
                        {
                            "id": int(ifc.getId()),
                            "class": int(ifc.getInterfaceClass()),
                            "subclass": int(ifc.getInterfaceSubclass()),
                            "protocol": int(ifc.getInterfaceProtocol()),
                        }
                    )
                info["all_usb_devices"].append(
                    {
                        "name": str(dev.getDeviceName()),
                        "vid": f"0x{int(dev.getVendorId()):04X}",
                        "pid": f"0x{int(dev.getProductId()):04X}",
                        "product": str(dev.getProductName() or ""),
                        "has_permission": bool(usb_mgr.hasPermission(dev)),
                        "interfaces": ifaces,
                    }
                )
        except Exception as exc:
            info["error"] = str(exc)
        return info
