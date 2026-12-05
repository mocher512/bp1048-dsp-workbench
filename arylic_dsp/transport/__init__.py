"""Transport factory: automatically selects Desktop HIDAPI or Android USB Host."""

from __future__ import annotations

import os
import sys

from .base import DEFAULT_VID, DeviceDescriptor, HidTransport


def is_android() -> bool:
    return (
        sys.platform == "android"
        or "MAIN_ACTIVITY_HOST_CLASS_NAME" in os.environ
        or "ANDROID_ARGUMENT" in os.environ
        or "ANDROID_PRIVATE" in os.environ
        or "ANDROID_ROOT" in os.environ
    )


def create_default_transport() -> HidTransport:
    if is_android():
        from .android_usb import AndroidUsbHidTransport
        return AndroidUsbHidTransport()
    from .desktop_hid import DesktopHidTransport
    return DesktopHidTransport()


__all__ = [
    "DEFAULT_VID",
    "DeviceDescriptor",
    "HidTransport",
    "create_default_transport",
    "is_android",
]
