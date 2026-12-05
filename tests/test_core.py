"""Regression tests for BP1048 protocol, transport abstraction, APO parser, and optimizer."""

from __future__ import annotations

import struct
import unittest
from unittest.mock import patch

from arylic_dsp import apo, optimizer, protocol as proto
from arylic_dsp.hid_transport import ArylicDspDevice
from arylic_dsp.transport.base import DeviceDescriptor, HidTransport


class MockHidTransport(HidTransport):
    """In-memory mock transport satisfying the exact HidTransport contract."""

    def __init__(self) -> None:
        self._open = False
        self._last_response = b""
        self.eq_state = proto.EqState(
            enabled=True,
            pre_gain_db=-1.5,
            filters=[proto.EqFilter(True, "PK", 100, 1.5, -4.0)] + [proto.EqFilter() for _ in range(9)],
        )

    @property
    def is_open(self) -> bool:
        return self._open

    def list_devices(self, vid: int = 0x8888) -> list[DeviceDescriptor]:
        return [
            DeviceDescriptor(
                path="mock://bp1048/0",
                vendor_id=0x8888,
                product_id=0x1717,
                manufacturer="MockArylic",
                product="Up2Stream Mock",
                interface_number=3,
                usage_page=0xFF00,
                transport="mock",
            )
        ]

    def open(self, path=None, vid: int = 0x8888) -> DeviceDescriptor:
        self._open = True
        return self.list_devices(vid)[0]

    def close(self) -> None:
        self._open = False

    def write_output_report(self, frame_256: bytes) -> int:
        parsed = proto.parse_frame(frame_256)
        assert parsed is not None
        cmd, payload = parsed
        if cmd == proto.CMD_SYSTEM_INFO:
            self._last_response = proto.build_frame(cmd, bytes([0x30, 0x00, 0x01]))
        elif cmd == proto.CMD_CATALOG:
            if payload == bytes([0x00]):
                # 1 EQ block (type 0x0004)
                self._last_response = proto.build_frame(cmd, bytes([0x00, 0x01, 0x04, 0x00]))
            elif payload == bytes([0x01]):
                self._last_response = proto.build_frame(cmd, bytes([0x01]) + b"2:Left Channel EQ\x00")
        elif cmd == 0x81:
            if len(payload) == 0:
                self._last_response = proto.encode_eq_full_frame(0x81, self.eq_state)
            elif len(payload) == 107 and payload[0] == 0xFF:
                self.eq_state = proto.decode_eq(payload)
                self._last_response = proto.encode_eq_full_frame(0x81, self.eq_state)
        elif cmd == proto.CMD_SAVE_FLASH:
            self._last_response = proto.build_frame(cmd, b"")
        return 256

    def get_input_report(self, report_id: int = 0x00, length: int = 256) -> bytes:
        return self._last_response.ljust(length, b"\x00")


class TestBp1048Core(unittest.TestCase):
    def test_eq_frame_roundtrip(self) -> None:
        st = proto.EqState(
            enabled=True,
            pre_gain_db=-3.25,
            filters=[
                proto.EqFilter(True, "PK", 65, 2.5, 6.25),
                proto.EqFilter(True, "HS", 8000, 0.707, -2.5),
            ]
            + [proto.EqFilter() for _ in range(8)],
        )
        frame = proto.encode_eq_full_frame(0x89, st)
        parsed = proto.parse_frame(frame)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        cmd, payload = parsed
        self.assertEqual(cmd, 0x89)
        decoded = proto.decode_eq(payload)
        self.assertTrue(decoded.enabled)
        self.assertAlmostEqual(decoded.pre_gain_db, -3.25, places=2)
        self.assertEqual(decoded.filters[0].freq_hz, 65)
        self.assertEqual(decoded.filters[1].filter_type, "HS")

    def test_mock_transport_device_flow(self) -> None:
        mock = MockHidTransport()
        dev = ArylicDspDevice(transport=mock)
        info = dev.open()
        self.assertEqual(info["transport"], "mock")
        self.assertEqual(len(dev.catalog), 1)
        eq = dev.read_effect(0x81)
        self.assertEqual(eq["filters"][0]["freq_hz"], 100)

        # Write reversible change and read back
        new_eq = proto.EqState.from_dict(eq)
        new_eq.filters[0].freq_hz = 125
        updated = dev.write_eq(0x81, new_eq)
        self.assertEqual(updated["filters"][0]["freq_hz"], 125)
        dev.close()
        self.assertFalse(dev.connected)

    def test_apo_combined_export_and_parse(self) -> None:
        l_eq = proto.EqState(True, 0.0, [proto.EqFilter(True, "PK", 70, 2.0, -5.0)] + [proto.EqFilter() for _ in range(9)])
        r_eq = proto.EqState(True, 0.0, [proto.EqFilter(True, "HS", 6000, 0.7, 2.5)] + [proto.EqFilter() for _ in range(9)])
        gains = [{"name": "Pre Gain", "state": {"enabled": True, "mute": False, "gain_db": -5.0}}]
        txt = apo.export_combined_apo_text(l_eq, r_eq, gains=gains)
        parsed = apo.parse_apo_text(txt)
        self.assertIn("L", parsed["channels"])
        self.assertIn("R", parsed["channels"])
        self.assertEqual(parsed["channels"]["L"]["eq_state"]["active_count"], 1)
        self.assertEqual(parsed["channels"]["R"]["eq_state"]["active_count"], 1)

    def test_optimizer_both_scipy_and_mobile_fallback(self) -> None:
        flts_l = [proto.EqFilter(True, "PK", 60 + i * 120, 2.5, (-1) ** i * 4.0) for i in range(12)]
        flts_r = [proto.EqFilter(True, "PK", 65 + i * 120, 2.4, (-1) ** i * 3.8) for i in range(12)]

        res_scipy = optimizer.optimize_split_lr(flts_l, flts_r)
        self.assertLess(res_scipy.rmse_l_db, 1.0)
        self.assertLess(res_scipy.rmse_r_db, 1.0)

        with patch.object(optimizer, "_scipy_least_squares", None):
            res_mobile = optimizer.optimize_split_lr(flts_l, flts_r)
            self.assertLess(res_mobile.rmse_l_db, 1.5)
            self.assertLess(res_mobile.rmse_r_db, 1.5)


if __name__ == "__main__":
    unittest.main()
