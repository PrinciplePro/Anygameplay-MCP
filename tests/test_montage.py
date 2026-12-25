"""Offline unit tests for game_pilot.montage."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from game_pilot.errors import PilotError
from game_pilot.montage import compose_montage, export_mp4_if_available, save_montage


def _samples(n: int) -> list[tuple[float, Image.Image]]:
    return [
        (i * 0.25, Image.new("RGB", (320, 180), ((i * 25) % 255, (i * 50) % 255, 120)))
        for i in range(n)
    ]


class TestMontage(unittest.TestCase):
    def test_compose_montage_various_counts_and_max_width(self) -> None:
        for n in (1, 4, 9, 12, 16):
            img = compose_montage(_samples(n), max_width=1024, title=f"test {n}")
            self.assertLessEqual(img.width, 1024)
            self.assertGreater(img.height, 100)

    def test_compose_montage_empty_raises(self) -> None:
        with self.assertRaises(PilotError) as ctx:
            compose_montage([])
        self.assertEqual(ctx.exception.code, "CAPTURE_FAILED")

    def test_save_montage_writes_compressed_webp_and_diff_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta, inline_bytes, mime = save_montage(
                _samples(6),
                tmp,
                max_width=1280,
                fmt="webp",
                quality=80,
                inline=False,
                save_mp4=False,
            )
            self.assertTrue(meta["montage_path"].endswith(".webp"))
            self.assertTrue(Path(meta["montage_path"]).exists())
            self.assertFalse(meta["inline_sent"])
            self.assertIsNone(inline_bytes)
            self.assertIsNone(mime)
            self.assertGreater(meta["montage_bytes"], 100)
            self.assertEqual(meta["frames"], 6)
            self.assertGreater(meta["first_last_diff_pct"], 0.0)

    def test_export_mp4_graceful_when_ffmpeg_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("game_pilot.montage.shutil.which", return_value=None):
                path, reason = export_mp4_if_available(_samples(3), Path(tmp) / "out.mp4", fps=3.0)
                self.assertIsNone(path)
                self.assertIn("ffmpeg", reason or "")


if __name__ == "__main__":
    unittest.main()
