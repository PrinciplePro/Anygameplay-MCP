"""Offline unit tests for game_pilot.keys."""

from __future__ import annotations

import unittest

from game_pilot.errors import PilotError
from game_pilot.keys import (
    BUTTON_SPECS,
    normalize_button,
    resolve_key,
)


class TestKeys(unittest.TestCase):
    def test_core_movement_and_extended_flags(self) -> None:
        sc_w, ext_w, shift_w = resolve_key("w")
        self.assertGreater(sc_w, 0)
        self.assertFalse(ext_w)
        self.assertFalse(shift_w)

        sc_up, ext_up, shift_up = resolve_key("up")
        self.assertGreater(sc_up, 0)
        self.assertTrue(ext_up)
        self.assertFalse(shift_up)

        sc_rctrl, ext_rctrl, _ = resolve_key("rctrl")
        self.assertGreater(sc_rctrl, 0)
        self.assertTrue(ext_rctrl)

    def test_numpad_and_named_punctuation(self) -> None:
        for name in ("numpad0", "numpad5", "num9", "numlock", "divide", "minus", "equal", "lbracket", "grave"):
            sc, _, _ = resolve_key(name)
            self.assertGreater(sc, 0, f"Expected scan code for {name}")

    def test_space_and_f_keys(self) -> None:
        sc_sp, _, _ = resolve_key(" ")
        self.assertEqual(sc_sp, resolve_key("space")[0])
        for i in range(1, 13):
            sc, _, _ = resolve_key(f"f{i}")
            self.assertGreater(sc, 0)

    def test_mouse_buttons_including_side_buttons(self) -> None:
        self.assertEqual(normalize_button("left"), "left")
        self.assertEqual(normalize_button("lmb"), "left")
        self.assertEqual(normalize_button("rmb"), "right")
        self.assertEqual(normalize_button("mouse4"), "x1")
        self.assertEqual(normalize_button("mouse5"), "x2")
        self.assertIn("x1", BUTTON_SPECS)
        self.assertIn("x2", BUTTON_SPECS)

        with self.assertRaises(PilotError) as ctx:
            normalize_button("thumb99")
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_invalid_keys_raise_pilot_error(self) -> None:
        for bad in ("", "unknown_key_xyz"):
            with self.assertRaises(PilotError) as ctx:
                resolve_key(bad)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
