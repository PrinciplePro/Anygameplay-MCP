"""Offline tests for MCP server surface, inline image toggle, error wrapping, and CLI."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from game_pilot.cli import build_parser
from game_pilot.errors import PilotError
from game_pilot.server import create_server


class TestServerSurface(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_registers_exact_six_phase2_tools(self) -> None:
        mcp = create_server(out_dir=self._tmp.name)

        async def _check():
            tools = await mcp.list_tools()
            return [t.name for t in tools]

        names = sorted(asyncio.run(_check()))
        self.assertEqual(
            names,
            ["game_act", "game_play", "game_record", "game_snap", "game_stop", "game_target"],
        )

    def test_ime_soft_hint_vs_strong_warning(self) -> None:
        from game_pilot.win32_api import build_target_warnings

        with (
            patch("game_pilot.win32_api.is_current_process_elevated", return_value=False),
            patch("game_pilot.win32_api.is_process_elevated", return_value=False),
        ):
            # Chinese layout with IME closed (ENG sub-mode) -> info soft hint
            with patch(
                "game_pilot.win32_api.get_window_ime_info",
                return_value={"hkl": "0x08040804", "lang_id": "0x0804", "primary_lang": "0x04", "is_english": False, "ime_open": False},
            ):
                warnings, _ = build_target_warnings(1, 2, include_ime=True)
                self.assertEqual(warnings[0]["code"], "NON_ENGLISH_LAYOUT_SOFT")
                self.assertEqual(warnings[0]["severity"], "info")

            # IME actively open -> strong warning
            with patch(
                "game_pilot.win32_api.get_window_ime_info",
                return_value={"hkl": "0x08040804", "lang_id": "0x0804", "primary_lang": "0x04", "is_english": False, "ime_open": True},
            ):
                warnings2, _ = build_target_warnings(1, 2, include_ime=True)
                self.assertEqual(warnings2[0]["code"], "NON_ENGLISH_IME")
                self.assertEqual(warnings2[0]["severity"], "warning")

    def test_game_snap_inline_and_path_degradation(self) -> None:
        fake_win = {
            "hwnd": 42,
            "pid": 100,
            "process": "Cypher.exe",
            "title": "Cypher",
            "client_w": 640,
            "client_h": 360,
            "minimized": False,
            "foreground": True,
        }
        fake_cap = {
            "image": Image.new("RGB", (640, 360), (20, 120, 180)),
            "backend": "mss",
            "client_box": (0, 0, 640, 360),
            "visibility": {"occluded_pct": 0.0, "occluded_by": None, "offscreen_pct": 0.0},
            "moved_during_capture": False,
        }

        with (
            patch("game_pilot.server.resolve_target", return_value=fake_win),
            patch("game_pilot.server.get_window_dpi", return_value=96),
            patch("game_pilot.server.grab_game_frame", return_value=fake_cap),
            patch("game_pilot.server.build_target_warnings", return_value=([], {})),
        ):
            # Default: inline enabled -> [TextContent, ImageContent]
            with patch.dict(os.environ, {"GAME_PILOT_INLINE_IMAGE": "1"}):
                mcp_inline = create_server(default_target="Cypher.exe", out_dir=self._tmp.name)
                res = asyncio.run(mcp_inline.call_tool("game_snap", {}))
                self.assertFalse(res.is_error)
                self.assertEqual(len(res.content), 2)
                self.assertEqual(res.content[0].type, "text")
                self.assertEqual(res.content[1].type, "image")
                self.assertEqual(res.content[1].mime_type, "image/webp")
                meta = json.loads(res.content[0].text)
                self.assertTrue(meta["ok"])
                self.assertTrue(meta["inline_sent"])
                self.assertEqual(meta["capture_id"], "cap_1")
                self.assertTrue(meta["image_path"].endswith(".webp"))
                self.assertTrue(meta["raw_path"].endswith("latest_raw.png"))

            # Disabled: path-only -> [TextContent] with lightweight .webp view & lossless .png raw
            with patch.dict(os.environ, {"GAME_PILOT_INLINE_IMAGE": "0"}):
                mcp_path = create_server(default_target="Cypher.exe", out_dir=self._tmp.name)
                res2 = asyncio.run(mcp_path.call_tool("game_snap", {}))
                self.assertFalse(res2.is_error)
                self.assertEqual(len(res2.content), 1)
                self.assertEqual(res2.content[0].type, "text")
                meta2 = json.loads(res2.content[0].text)
                self.assertFalse(meta2["inline_sent"])
                self.assertEqual(meta2["inline_bytes"], 0)
                self.assertTrue(meta2["image_path"].endswith(".webp"))
                self.assertGreater(meta2["view_bytes"], 100)
                self.assertTrue(meta2["raw_path"].endswith("latest_raw.png"))

    def test_game_act_returns_structured_error_on_pilot_error(self) -> None:
        mcp = create_server(default_target="Cypher.exe", out_dir=self._tmp.name)
        err = PilotError("Not foreground", code="TARGET_NOT_FOREGROUND", details={"fg": "code.exe"})
        with patch("game_pilot.server.run_actions", side_effect=err):
            res = asyncio.run(mcp.call_tool("game_act", {"op": "click", "x": 0.5, "y": 0.5}))
            data = json.loads(res.content[0].text)
            self.assertFalse(data["ok"])
            self.assertEqual(data["code"], "TARGET_NOT_FOREGROUND")
            self.assertEqual(data["details"], {"fg": "code.exe"})

    def test_game_act_invalid_json_returns_structured_error(self) -> None:
        mcp = create_server(out_dir=self._tmp.name)
        res = asyncio.run(mcp.call_tool("game_act", {"actions_json": "{bad"}))
        data = json.loads(res.content[0].text)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "INVALID_INPUT")

    def test_cli_parser_has_all_expected_subcommands(self) -> None:
        parser = build_parser()
        # Ensure original subcommands + new info subcommand parse cleanly
        for argv in (
            ["list"],
            ["--target", "Cypher.exe", "info"],
            ["--target", "Cypher.exe", "snap", "--grid", "--from-last-raw", "--viewport", "hud"],
            ["--target", "Cypher.exe", "look", "--dx", "10", "--dy", "0"],
            ["--target", "Cypher.exe", "move", "--key", "w", "--sprint"],
            ["--target", "Cypher.exe", "key", "e"],
            ["--target", "Cypher.exe", "click", "--button", "x1", "--x", "0.5", "--y", "0.5"],
            ["--target", "Cypher.exe", "drag", "0.1", "0.1", "0.5", "0.5"],
            ["--target", "Cypher.exe", "scroll", "-3"],
            ["--target", "Cypher.exe", "type", "abc", "--enter"],
            ["--target", "Cypher.exe", "seq", "[]"],
            ["release"],
            ["mcp"],
        ):
            args = parser.parse_args(argv)
            self.assertTrue(args.cmd)


if __name__ == "__main__":
    unittest.main()
