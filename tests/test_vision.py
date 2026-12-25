"""Offline unit tests for game_pilot.vision and game_pilot.capture diagnostics."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from game_pilot.capture import analyze_frame, is_black_frame
from game_pilot.errors import PilotError
from game_pilot.vision import VisionStore, draw_normalized_grid, encode_inline_image


def _make_sample_image(width: int = 1000, height: int = 500, color: tuple[int, int, int] = (40, 80, 120)) -> Image.Image:
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([200, 100, 400, 250], fill=(220, 60, 60))
    return img


class TestCaptureDiagnostics(unittest.TestCase):
    def test_black_frame_detection(self) -> None:
        black = Image.new("RGB", (320, 180), (0, 0, 0))
        self.assertTrue(is_black_frame(black))
        bright = _make_sample_image(320, 180)
        self.assertFalse(is_black_frame(bright))

    def test_analyze_frame_warnings(self) -> None:
        img = _make_sample_image(320, 180)
        vis = {"occluded_pct": 25.0, "occluded_by": {"process": "chrome.exe", "title": "Docs"}, "offscreen_pct": 10.0}
        warnings, fhash, black = analyze_frame(img, prev_hash=None, visibility_info=vis, moved_during_capture=True)
        codes = {w["code"] for w in warnings}
        self.assertFalse(black)
        self.assertIn("TARGET_OCCLUDED", codes)
        self.assertIn("TARGET_OFFSCREEN", codes)
        self.assertIn("WINDOW_MOVED_DURING_CAPTURE", codes)

        # Identical second frame triggers FRAME_IDENTICAL
        warnings2, _, _ = analyze_frame(img, prev_hash=fhash)
        self.assertEqual([w["code"] for w in warnings2], ["FRAME_IDENTICAL"])

        # Black frame triggers BLACK_FRAME
        bw, _, is_blk = analyze_frame(Image.new("RGB", (320, 180), (1, 1, 1)), prev_hash=None)
        self.assertTrue(is_blk)
        self.assertIn("BLACK_FRAME", {w["code"] for w in bw})


class TestVisionStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = VisionStore(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _store(self, img: Image.Image, **kwargs):
        defaults = dict(
            hwnd=1234,
            pid=5678,
            process="Cypher.exe",
            title="Cypher",
            foreground=True,
            client_rect=(100, 50, img.width, img.height),
            dpi=96,
            backend="mss",
        )
        defaults.update(kwargs)
        return self.store.process_and_store(img, **defaults)

    def test_capture_id_monotonic_and_stale_guard(self) -> None:
        img = _make_sample_image(1000, 500)
        m1, raw1, mime1 = self._store(img, inline=True, inline_format="webp")
        self.assertEqual(m1["capture_id"], "cap_1")
        self.assertIsNone(m1["diff_pct"])
        self.assertIsNotNone(raw1)
        self.assertEqual(mime1, "image/webp")

        m2, _, _ = self._store(_make_sample_image(1000, 500, color=(90, 90, 90)), inline=False)
        self.assertEqual(m2["capture_id"], "cap_2")
        self.assertGreater(m2["diff_pct"], 10.0)
        self.assertFalse(m2["inline_sent"])
        self.assertEqual(m2["inline_bytes"], 0)

        with self.assertRaises(PilotError) as ctx:
            self.store.resolve_point(
                1234, 100, 100,
                scope="image",
                capture_id="cap_1",
                current_client_box=(100, 50, 1000, 500),
                current_dpi=96,
            )
        self.assertEqual(ctx.exception.code, "STALE_CAPTURE_ID")

    def test_geometry_drift_blocks_click(self) -> None:
        img = _make_sample_image(1000, 500)
        m, _, _ = self._store(img)
        # Moved window
        with self.assertRaises(PilotError) as ctx:
            self.store.resolve_point(
                1234, 0.5, 0.5,
                scope="normalized",
                capture_id=m["capture_id"],
                current_client_box=(120, 50, 1000, 500),
                current_dpi=96,
            )
        self.assertEqual(ctx.exception.code, "FRAME_GEOMETRY_CHANGED")

        # DPI change
        with self.assertRaises(PilotError) as ctx2:
            self.store.resolve_point(
                1234, 500, 250,
                scope="image",
                capture_id=m["capture_id"],
                current_client_box=(100, 50, 1000, 500),
                current_dpi=144,
            )
        self.assertEqual(ctx2.exception.code, "FRAME_GEOMETRY_CHANGED")

    def test_image_and_viewport_mapping_plus_from_last_raw(self) -> None:
        img = _make_sample_image(1000, 500)
        m1, _, _ = self._store(img, crop=[0.2, 0.2, 0.6, 0.6], define_viewport="cipher_panel", max_width=200)
        self.assertEqual(m1["crop_px"], [200, 100, 600, 300])
        self.assertEqual(m1["view_size"], [200, 100])
        self.assertEqual(m1["defined_viewport"], "cipher_panel")

        # Image pixel (0, 0) maps to client_origin + crop_px[:2] = (300, 150)
        sx0, sy0 = self.store.resolve_point(
            1234, 0, 0,
            scope="image",
            capture_id=m1["capture_id"],
            current_client_box=(100, 50, 1000, 500),
            current_dpi=96,
        )
        self.assertEqual((sx0, sy0), (300, 150))

        # Image pixel (199, 99) maps to client_origin + (599, 299) = (699, 349)
        sx1, sy1 = self.store.resolve_point(
            1234, 199, 99,
            scope="image",
            capture_id=m1["capture_id"],
            current_client_box=(100, 50, 1000, 500),
            current_dpi=96,
        )
        self.assertEqual((sx1, sy1), (699, 349))

        # Zoom from lossless latest_raw.png using saved viewport name
        raw_img, rec = self.store.load_last_raw()
        self.assertEqual(raw_img.size, (1000, 500))
        m2, _, _ = self._store(
            raw_img,
            hwnd=rec.hwnd,
            viewport="cipher_panel",
            from_last_raw=True,
            nearest=True,
            scale=2.0,
            max_width=1280,
            grid=True,
        )
        self.assertEqual(m2["viewport"], "cipher_panel")
        self.assertEqual(m2["view_size"], [800, 400])
        self.assertTrue(m2["from_last_raw"])

        # Persisted viewport survives reload
        reloaded = VisionStore(Path(self._tmp.name))
        self.assertIn("cipher_panel", reloaded.list_viewports())
        self.assertTrue(reloaded.delete_viewport("cipher_panel"))
        self.assertNotIn("cipher_panel", reloaded.list_viewports())

    def test_normalized_without_capture_id_backwards_compat(self) -> None:
        sx, sy = self.store.resolve_point(
            999, 0.5, 0.5,
            scope="normalized",
            capture_id=None,
            current_client_box=(100, 200, 1001, 501),
            current_dpi=96,
        )
        self.assertEqual((sx, sy), (600, 450))

    def test_grid_and_inline_encoders(self) -> None:
        img = _make_sample_image(640, 360)
        gridded = draw_normalized_grid(img)
        self.assertEqual(gridded.size, img.size)
        for fmt, mime in (("webp", "image/webp"), ("jpeg", "image/jpeg"), ("png", "image/png")):
            data, got_mime = encode_inline_image(img, fmt=fmt, quality=80)
            self.assertEqual(got_mime, mime)
            self.assertGreater(len(data), 100)


if __name__ == "__main__":
    unittest.main()
