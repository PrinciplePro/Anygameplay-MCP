"""Background frame sampler (thread-local mss), pure-Pillow Montage builder, and optional ffmpeg MP4."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .errors import PilotError
from .vision import encode_compressed_image
from .win32_api import get_client_box, guard_abort

MAX_FRAMES_HARD_CAP = 16


def _choose_cols(n: int) -> int:
    if n <= 1:
        return 1
    if n <= 4:
        return 2
    if n <= 9:
        return 3
    return 4


def _compute_thumb_diff_pct(a: Image.Image, b: Image.Image) -> float:
    ta = a.convert("L").resize((120, 68), Image.Resampling.BILINEAR)
    tb = b.convert("L").resize((120, 68), Image.Resampling.BILINEAR)
    diff = ImageChops.difference(ta, tb)
    hist = diff.histogram()
    changed = sum(hist[11:])
    return round(100.0 * changed / (ta.width * ta.height), 2)


def compose_montage(
    samples: list[tuple[float, Image.Image]],
    *,
    max_width: int = 1280,
    cols: int = 0,
    title: str = "",
) -> Image.Image:
    """Stitch (elapsed_s, image) tiles into a single timestamped contact-sheet Montage."""
    if not samples:
        raise PilotError("No frames captured for Montage.", code="CAPTURE_FAILED")

    n = len(samples)
    c = cols if cols > 0 else _choose_cols(n)
    c = max(1, min(c, n))
    rows = (n + c - 1) // c

    # Normalize all tiles to the first frame's size
    tw, th = samples[0][1].size
    tw = max(1, tw)
    th = max(1, th)
    pad = 4
    header_h = 24 if title else 0

    canvas_w = c * tw + (c + 1) * pad
    canvas_h = header_h + rows * th + (rows + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 18, 22))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    if title:
        draw.text((pad + 2, 5), title, fill=(220, 235, 255), font=font)

    for idx, (elapsed_s, img) in enumerate(samples):
        r = idx // c
        col = idx % c
        tile = img.convert("RGB")
        if tile.size != (tw, th):
            tile = tile.resize((tw, th), Image.Resampling.BILINEAR)
        x = pad + col * (tw + pad)
        y = header_h + pad + r * (th + pad)
        canvas.paste(tile, (x, y))

        label = f"#{idx + 1} +{elapsed_s:.2f}s"
        badge_w = min(tw - 4, max(78, len(label) * 7 + 8))
        draw.rectangle([x + 3, y + 3, x + 3 + badge_w, y + 20], fill=(0, 0, 0))
        draw.text((x + 7, y + 6), label, fill=(255, 235, 110), font=font)

    if max_width > 0 and canvas.width > max_width:
        ratio = float(max_width) / float(canvas.width)
        canvas = canvas.resize(
            (int(max_width), max(1, int(round(canvas.height * ratio)))),
            Image.Resampling.LANCZOS,
        )
    return canvas


def export_mp4_if_available(
    samples: list[tuple[float, Image.Image]],
    out_mp4: Path,
    fps: float,
) -> tuple[Optional[str], Optional[str]]:
    """Optional MP4 export via ffmpeg. Gracefully returns (None, reason) if unavailable."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None, "ffmpeg not found in PATH"
    if not samples:
        return None, "no samples to encode"

    w, h = samples[0][1].size
    # libx264 requires even dimensions
    w = max(2, w - (w % 2))
    h = max(2, h - (h % 2))
    eff_fps = max(0.5, min(30.0, float(fps)))

    raw_frames = bytearray()
    for _, im in samples:
        rgb = im.convert("RGB")
        if rgb.size != (w, h):
            rgb = rgb.resize((w, h), Image.Resampling.BILINEAR)
        raw_frames.extend(rgb.tobytes())

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{w}x{h}",
        "-r", f"{eff_fps:.2f}",
        "-i", "-",
        "-an",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=bytes(raw_frames),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="ignore").strip().splitlines()
            return None, (err[-1] if err else f"ffmpeg exited {proc.returncode}")
        return str(out_mp4.resolve()), None
    except Exception as exc:
        return None, str(exc)


class FrameSampler:
    """Thread-safe background mss sampler creating/closing its own mss instance inside its thread."""

    def __init__(
        self,
        hwnd: int,
        *,
        fps: float = 3.0,
        max_frames: int = 12,
        tile_width: int = 360,
    ) -> None:
        self.hwnd = int(hwnd)
        self.fps = max(0.5, min(10.0, float(fps)))
        self.max_frames = max(1, min(MAX_FRAMES_HARD_CAP, int(max_frames)))
        self.tile_width = max(160, min(640, int(tile_width)))

        self._lock = threading.Lock()
        self._samples: list[tuple[float, Image.Image]] = []
        self._stop_evt = threading.Event()
        self._shot_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._t0 = 0.0
        self.errors: list[str] = []

    def start(self) -> None:
        self._stop_evt.clear()
        self._shot_evt.clear()
        self._t0 = time.perf_counter()
        self._thread = threading.Thread(
            target=self._loop,
            name="game-pilot-sampler",
            daemon=True,
        )
        self._thread.start()

    def trigger_shot(self) -> None:
        """Request an immediate extra sample (used by DSL/timeline 'shot' op)."""
        self._shot_evt.set()

    def stop(self) -> list[tuple[float, Image.Image]]:
        self._stop_evt.set()
        self._shot_evt.set()
        t = self._thread
        if t is not None:
            t.join(timeout=2.0)
        with self._lock:
            return list(self._samples)

    def _downscale_tile(self, img: Image.Image) -> Image.Image:
        if img.width <= self.tile_width:
            return img
        ratio = float(self.tile_width) / float(img.width)
        return img.resize(
            (self.tile_width, max(1, int(round(img.height * ratio)))),
            Image.Resampling.BILINEAR,
        )

    def _grab_one(self, sct: Any) -> Optional[tuple[float, Image.Image]]:
        l, t, w, h = get_client_box(self.hwnd)
        shot = sct.grab({"left": l, "top": t, "width": w, "height": h})
        raw = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        thumb = self._downscale_tile(raw)
        elapsed = max(0.0, time.perf_counter() - self._t0)
        return elapsed, thumb

    def _append(self, item: tuple[float, Image.Image]) -> None:
        with self._lock:
            if len(self._samples) < self.max_frames:
                self._samples.append(item)
            else:
                # Keep first frame, evenly thin middle, keep latest
                self._samples[-1] = item

    def _loop(self) -> None:
        import mss  # type: ignore

        interval = 1.0 / self.fps
        next_t = self._t0
        try:
            with mss.mss() as sct:
                while not self._stop_evt.is_set():
                    try:
                        item = self._grab_one(sct)
                        if item is not None:
                            self._append(item)
                    except Exception as exc:
                        if len(self.errors) < 5:
                            self.errors.append(f"{type(exc).__name__}: {exc}")

                    next_t += interval
                    now = time.perf_counter()
                    wait_s = max(0.01, next_t - now)
                    triggered = self._shot_evt.wait(timeout=wait_s)
                    if triggered:
                        self._shot_evt.clear()
                        if self._stop_evt.is_set():
                            break
                        next_t = time.perf_counter()
        except Exception as exc:
            self.errors.append(f"mss_init_failed:{type(exc).__name__}: {exc}")


def save_montage(
    samples: list[tuple[float, Image.Image]],
    out_dir: str | Path,
    *,
    max_width: int = 1280,
    fmt: str = "webp",
    quality: int = 82,
    inline: bool = False,
    save_mp4: bool = False,
    fps: float = 3.0,
    title: str = "",
    filename_stem: str = "latest_montage",
) -> tuple[dict[str, Any], Optional[bytes], Optional[str]]:
    """Build and persist a compressed Montage image (+ optional MP4) and diff telemetry."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    montage_img = compose_montage(samples, max_width=max_width, title=title)
    encoded, mime, ext = encode_compressed_image(montage_img, fmt=fmt, quality=quality)
    montage_file = out_path / f"{filename_stem}.{ext}"
    montage_file.write_bytes(encoded)

    diffs: list[float] = []
    for i in range(1, len(samples)):
        diffs.append(_compute_thumb_diff_pct(samples[i - 1][1], samples[i][1]))
    first_last_diff = _compute_thumb_diff_pct(samples[0][1], samples[-1][1]) if len(samples) >= 2 else 0.0

    mp4_path: Optional[str] = None
    mp4_note: Optional[str] = None
    if save_mp4:
        mp4_path, mp4_note = export_mp4_if_available(samples, out_path / f"{filename_stem}.mp4", fps=fps)

    meta: dict[str, Any] = {
        "montage_path": str(montage_file.resolve()),
        "montage_size": [montage_img.width, montage_img.height],
        "montage_bytes": len(encoded),
        "montage_mime": mime,
        "frames": len(samples),
        "timestamps_s": [round(ts, 2) for ts, _ in samples],
        "first_last_diff_pct": first_last_diff,
        "max_step_diff_pct": max(diffs) if diffs else 0.0,
        "avg_step_diff_pct": round(sum(diffs) / len(diffs), 2) if diffs else 0.0,
        "inline_sent": bool(inline),
        "inline_bytes": len(encoded) if inline else 0,
        "inline_mime": mime if inline else None,
    }
    if mp4_path:
        meta["mp4_path"] = mp4_path
    elif mp4_note:
        meta["mp4_skipped"] = mp4_note

    return meta, (encoded if inline else None), (mime if inline else None)


def record_game(
    win: dict[str, Any],
    out_dir: str | Path,
    *,
    seconds: float = 3.0,
    fps: float = 3.0,
    max_frames: int = 12,
    tile_width: int = 360,
    max_width: int = 1280,
    fmt: str = "webp",
    quality: int = 82,
    inline: bool = False,
    save_mp4: bool = False,
) -> tuple[dict[str, Any], Optional[bytes], Optional[str]]:
    """Observe-only timed capture producing a timestamped Montage (never sends input)."""
    dur_s = max(0.2, min(15.0, float(seconds)))
    eff_fps = max(0.5, min(10.0, float(fps)))
    eff_max = max(1, min(MAX_FRAMES_HARD_CAP, int(max_frames)))

    sampler = FrameSampler(win["hwnd"], fps=eff_fps, max_frames=eff_max, tile_width=tile_width)
    sampler.start()
    try:
        deadline = time.perf_counter() + dur_s
        while time.perf_counter() < deadline:
            guard_abort()
            time.sleep(min(0.025, max(0.001, deadline - time.perf_counter())))
    finally:
        samples = sampler.stop()

    meta, inline_bytes, mime = save_montage(
        samples,
        out_dir,
        max_width=max_width,
        fmt=fmt,
        quality=quality,
        inline=inline,
        save_mp4=save_mp4,
        fps=eff_fps,
        title=f"record: {win['process']} ({dur_s:.1f}s @ {eff_fps:.1f}fps)",
        filename_stem="latest_record_montage",
    )
    meta["target"] = win["process"]
    meta["seconds"] = dur_s
    meta["fps"] = eff_fps
    if sampler.errors:
        meta["sampler_errors"] = sampler.errors
    return meta, inline_bytes, mime
