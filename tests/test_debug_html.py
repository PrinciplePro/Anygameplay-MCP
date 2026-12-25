"""Offline unit tests for game_pilot.debug_html."""

from __future__ import annotations

import io
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from game_pilot.debug_html import DebugHtmlLogger


class TestDebugHtml(unittest.TestCase):
    def test_disabled_writes_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logger = DebugHtmlLogger(debug_dir="")
            self.assertFalse(logger.enabled)
            logger.log_call("game_snap", {"grid": True}, {"ok": True})
            self.assertIsNone(logger.log_path)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_enabled_writes_escaped_html_with_embedded_webp_thumb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logger = DebugHtmlLogger(debug_dir=tmp, thumb_max_width=320, thumb_quality=70)
            self.assertTrue(logger.enabled)
            buf = io.BytesIO()
            Image.new("RGB", (800, 450), (30, 140, 200)).save(buf, format="PNG")
            logger.log_call("game_snap", {"note": "<script>"}, {"ok": True}, image_bytes=buf.getvalue())
            self.assertIsNotNone(logger.log_path)
            content = Path(logger.log_path).read_text(encoding="utf-8")
            self.assertIn("game_snap", content)
            self.assertIn("&lt;script&gt;", content)
            self.assertIn("data:image/webp;base64,", content)


if __name__ == "__main__":
    unittest.main()
