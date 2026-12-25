"""Offline unit tests for game_pilot.presence (Raw Input structs & PhysicalInputTracker)."""

from __future__ import annotations

import ctypes
import unittest

from game_pilot.presence import (
    PhysicalInputTracker,
    RAWINPUTHEADER,
    RI_KEY_BREAK,
)


class TestPresenceTracker(unittest.TestCase):
    def test_rawinputheader_size_matches_platform(self) -> None:
        # On 64-bit Windows: DWORD(4) + DWORD(4) + HANDLE(8) + WPARAM(8) = 24 bytes
        expected = 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16
        self.assertEqual(ctypes.sizeof(RAWINPUTHEADER), expected)

    def test_ignores_synthetic_hdevice_zero(self) -> None:
        tr = PhysicalInputTracker(deadzone_px=25.0, window_s=0.35, grace_ms=100.0)
        tr.arm(now_s=1.0)
        self.assertIsNone(tr.on_raw_keyboard(0, 0x11, 0, 0x57, now_s=2.0))
        self.assertIsNone(tr.on_raw_mouse(0, 0, 0x0001, 500, 500, now_s=2.0))
        self.assertIsNone(tr.triggered_reason)
        self.assertEqual(tr.seen_synthetic_count, 2)
        self.assertEqual(tr.seen_physical_count, 0)

    def test_grace_window_and_key_break_ignored(self) -> None:
        tr = PhysicalInputTracker(deadzone_px=25.0, window_s=0.35, grace_ms=120.0)
        tr.arm(now_s=1.0)
        # Inside 120ms grace period -> ignored
        self.assertIsNone(tr.on_raw_keyboard(123, 0x11, 0, 0x57, now_s=1.05))
        # After grace period, key-up (RI_KEY_BREAK) -> ignored
        self.assertIsNone(tr.on_raw_keyboard(123, 0x11, RI_KEY_BREAK, 0x57, now_s=1.20))
        # Physical key-down after grace -> triggers!
        reason = tr.on_raw_keyboard(123, 0x11, 0, 0x57, now_s=1.25)
        self.assertIsNotNone(reason)
        self.assertIn("keyboard", (reason or "").lower())

    def test_mouse_deadzone_sliding_window(self) -> None:
        tr = PhysicalInputTracker(deadzone_px=25.0, window_s=0.30, grace_ms=0.0)
        tr.arm(now_s=0.0)

        # Tiny bump < 25px -> ignored
        self.assertIsNone(tr.on_raw_mouse(99, 0, 0, 8, 6, now_s=0.10))   # 10px
        # Wait past window_s so old sample expires
        self.assertIsNone(tr.on_raw_mouse(99, 0, 0, 8, 6, now_s=0.60))   # 10px again
        # Slow cumulative movement inside window reaches >= 25px -> triggers!
        self.assertIsNone(tr.on_raw_mouse(99, 0, 0, 8, 6, now_s=0.70))   # 20px total
        reason = tr.on_raw_mouse(99, 0, 0, 6, 4, now_s=0.75)             # ~27.2px path
        self.assertIsNotNone(reason)
        self.assertIn("deadzone", (reason or "").lower())

    def test_physical_mouse_button_triggers_immediately(self) -> None:
        tr = PhysicalInputTracker(deadzone_px=25.0, grace_ms=0.0)
        tr.arm(now_s=0.0)
        reason = tr.on_raw_mouse(77, 0, 0x0001, 0, 0, now_s=0.1)  # LEFT_BUTTON_DOWN
        self.assertIsNotNone(reason)
        self.assertIn("button", (reason or "").lower())


if __name__ == "__main__":
    unittest.main()
