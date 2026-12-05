"""Platform-independent USB HID transport contract for BP1048 / MVSilicon DSP."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

DEFAULT_VID = 0x8888
KNOWN_PIDS = (0x1717, 0x1719, 0x171E)
VENDOR_USAGE_PAGE = 0xFF00
HID_REPORT_SIZE = 256


@dataclass
class DeviceDescriptor:
    path: str
    vendor_id: int
    product_id: int
    manufacturer: str = ""
    product: str = ""
    serial: str = ""
    interface_number: int = -1
    usage_page: int = 0
    usage: int = 0
    transport: str = "unknown"
    raw_path: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "vendor_id": self.vendor_id,
            "product_id": self.product_id,
            "manufacturer": self.manufacturer,
            "product": self.product,
            "serial": self.serial,
            "interface_number": self.interface_number,
            "usage_page": self.usage_page,
            "usage": self.usage,
            "transport": self.transport,
        }


class HidTransport(ABC):
    """Abstract transport layer implemented by Desktop (hidapi) and Android (USB Host / PyJNIus)."""

    @property
    @abstractmethod
    def is_open(self) -> bool:
        ...

    @abstractmethod
    def list_devices(self, vid: int = DEFAULT_VID) -> list[DeviceDescriptor]:
        ...

    @abstractmethod
    def open(self, path: bytes | str | None = None, vid: int = DEFAULT_VID) -> DeviceDescriptor:
        ...

    @abstractmethod
    def close(self) -> None:
        ...

    @abstractmethod
    def write_output_report(self, frame_256: bytes) -> int:
        """Write a 256-byte padded ACP frame as HID Output Report (Report ID 0)."""
        ...

    @abstractmethod
    def get_input_report(self, report_id: int = 0x00, length: int = HID_REPORT_SIZE) -> bytes:
        """Read back a 256-byte HID Input Report (without leading Report ID byte)."""
        ...

    def diagnostics(self) -> dict[str, Any]:
        return {
            "transport": self.__class__.__name__,
            "is_open": self.is_open,
            "devices": [d.to_dict() for d in self.list_devices()],
        }
