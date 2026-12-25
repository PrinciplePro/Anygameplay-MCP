"""VisionStore: capture_id cache, geometry-drift guards, named viewports, grid, diff_pct, inline encoding."""

from __future__ import annotations

from dataclasses import dataclass
import io
import json
from pathlib import Path
import time
from typing import Any, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .capture import analyze_frame
from .errors import PilotError

MAX_CACHE_RECORDS = 16


@dataclass(frozen=True)
class CaptureRecord:
    capture_id: str
    hwnd: int
    pid: int
    process: str
    title: str
    client_rect: tuple[int, int, int, int]  # (left, top, width, height)
    dpi: int
    crop_px: tuple[int, int, int, int]      # (x1, y1, x2, y2) relative to client_rect
    view_size: tuple[int, int]              # (vw, vh) of returned image
    raw_path: str
    image_path: str
    timestamp: float


def validate_norm_box(box: list[float] | tuple[float, ...], name: str = "crop") -> tuple[float, float, float, float]:
    if len(box) != 4:
        raise PilotError(f"{name} must be [x1, y1, x2, y2] normalized in [0.0, 1.0].", code="INVALID_INPUT")
    x1, y1, x2, y2 = (float(v) for v in box)
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        raise PilotError(
            f"Invalid normalized {name} box: [{x1}, {y1}, {x2}, {y2}].",
            code="INVALID_INPUT",
        )
    return (x1, y1, x2, y2)


def draw_normalized_grid(img: Image.Image) -> Image.Image:
    w, h = img.size
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()
    for step in range(1, 10):
        t = step / 10.0
        x = int(round(w * t))
        y = int(round(h * t))
        col = (0, 255, 180, 110) if step == 5 else (255, 255, 0, 75)
        draw.line([(x, 0), (x, h)], fill=col, width=1)
        draw.line([(0, y), (w, y)], fill=col, width=1)
        label = f"{t:.1f}"
        draw.rectangle([x + 2, 2, x + 28, 16], fill=(0, 0, 0, 150))
        draw.text((x + 4, 3), label, fill=(255, 255, 0, 230), font=font)
        draw.rectangle([2, y + 2, 28, y + 16], fill=(0, 0, 0, 150))
        draw.text((4, y + 3), label, fill=(255, 255, 0, 230), font=font)
    return Image.alpha_composite(base, overlay).convert("RGB")


def encode_compressed_image(img: Image.Image, fmt: str = "webp", quality: int = 82) -> tuple[bytes, str, str]:
    """Encode an RGB image to (bytes, mime_type, file_ext)."""
    f = (fmt or "webp").strip().lower()
    q = max(30, min(100, int(quality or 82)))
    buf = io.BytesIO()
    if f in ("jpg", "jpeg"):
        img.convert("RGB").save(buf, format="JPEG", quality=q, optimize=True)
        return buf.getvalue(), "image/jpeg", "jpg"
    if f == "png":
        img.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue(), "image/png", "png"
    # Default: webp (much smaller than PNG for LLM context & path-only reads)
    img.convert("RGB").save(buf, format="WEBP", quality=q, method=4)
    return buf.getvalue(), "image/webp", "webp"


def encode_inline_image(img: Image.Image, fmt: str = "webp", quality: int = 82) -> tuple[bytes, str]:
    data, mime, _ = encode_compressed_image(img, fmt=fmt, quality=quality)
    return data, mime


class VisionStore:
    """Manages lossless raw cache, capture_id freshness, viewports, and coordinate mapping."""

    def __init__(self, out_dir: str | Path) -> None:
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.raw_file = self.out_dir / "latest_raw.png"
        self.viewports_file = self.out_dir / "viewports.json"

        self._seq: int = 0
        self._records: dict[str, CaptureRecord] = {}
        self._latest_id: Optional[str] = None
        self._prev_thumb: Optional[Image.Image] = None
        self._prev_hash: Optional[str] = None
        self._viewports: dict[str, list[float]] = self._load_viewports()

    def _load_viewports(self) -> dict[str, list[float]]:
        if not self.viewports_file.exists():
            return {}
        try:
            data = json.loads(self.viewports_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                out: dict[str, list[float]] = {}
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, list) and len(v) == 4:
                        out[k] = [float(x) for x in v]
                return out
        except Exception:
            pass
        return {}

    def _save_viewports(self) -> None:
        self.viewports_file.write_text(
            json.dumps(self._viewports, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_viewports(self) -> dict[str, list[float]]:
        return dict(self._viewports)

    def set_viewport(self, name: str, box: list[float] | tuple[float, ...]) -> list[float]:
        key = name.strip()
        if not key:
            raise PilotError("Viewport name cannot be empty.", code="INVALID_INPUT")
        norm = list(validate_norm_box(box, name="viewport"))
        self._viewports[key] = norm
        self._save_viewports()
        return norm

    def delete_viewport(self, name: str) -> bool:
        key = name.strip()
        if key in self._viewports:
            del self._viewports[key]
            self._save_viewports()
            return True
        return False

    def get_viewport(self, name: str) -> tuple[float, float, float, float]:
        key = name.strip()
        if key not in self._viewports:
            raise PilotError(
                f"Viewport '{key}' not found. Available: {sorted(self._viewports.keys())}",
                code="INVALID_INPUT",
            )
        return validate_norm_box(self._viewports[key], name=f"viewport:{key}")

    def _next_id(self) -> str:
        self._seq += 1
        return f"cap_{self._seq}"

    def _compute_diff_pct(self, img: Image.Image) -> Optional[float]:
        thumb = img.convert("L").resize((160, 90), Image.Resampling.BILINEAR)
        if self._prev_thumb is None or self._prev_thumb.size != thumb.size:
            self._prev_thumb = thumb
            return None
        diff = ImageChops.difference(self._prev_thumb, thumb)
        hist = diff.histogram()
        changed = sum(hist[11:])  # ignore tiny compression/dither noise
        pct = round(100.0 * changed / (thumb.width * thumb.height), 2)
        self._prev_thumb = thumb
        return pct

    @property
    def latest_record(self) -> Optional[CaptureRecord]:
        if self._latest_id is None:
            return None
        return self._records.get(self._latest_id)

    def load_last_raw(self) -> tuple[Image.Image, CaptureRecord]:
        if not self.raw_file.exists() or self.latest_record is None:
            raise PilotError(
                "No cached latest_raw.png yet. Run a normal capture first.",
                code="INVALID_INPUT",
            )
        rec = self.latest_record
        with Image.open(self.raw_file) as im:
            return im.convert("RGB"), rec

    def process_and_store(
        self,
        raw_img: Image.Image,
        *,
        hwnd: int,
        pid: int,
        process: str,
        title: str,
        foreground: bool,
        client_rect: tuple[int, int, int, int],
        dpi: int,
        backend: str,
        visibility_info: Optional[dict[str, Any]] = None,
        moved_during_capture: bool = False,
        crop: Optional[list[float] | tuple[float, ...]] = None,
        viewport: str = "",
        define_viewport: str = "",
        from_last_raw: bool = False,
        scale: float = 1.0,
        max_width: int = 1280,
        grid: bool = False,
        nearest: bool = False,
        inline: bool = True,
        inline_format: str = "webp",
        inline_quality: int = 82,
        extra_warnings: Optional[list[dict[str, Any]]] = None,
    ) -> tuple[dict[str, Any], Optional[bytes], Optional[str]]:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        w, h = raw_img.size

        if from_last_raw:
            diff_pct = None
            warnings: list[dict[str, Any]] = []
            frame_hash = self._prev_hash or ""
            black = False
        else:
            raw_img.save(self.raw_file, format="PNG")
            diff_pct = self._compute_diff_pct(raw_img)
            warnings, frame_hash, black = analyze_frame(
                raw_img,
                prev_hash=self._prev_hash,
                visibility_info=visibility_info,
                moved_during_capture=moved_during_capture,
            )
            self._prev_hash = frame_hash

        if extra_warnings:
            warnings.extend(extra_warnings)

        # Determine effective normalized crop box
        active_box: Optional[tuple[float, float, float, float]] = None
        used_viewport = ""
        if crop is not None:
            active_box = validate_norm_box(crop, name="crop")
        elif viewport.strip():
            active_box = self.get_viewport(viewport)
            used_viewport = viewport.strip()

        saved_viewport = ""
        if define_viewport.strip():
            to_save = active_box if active_box is not None else (0.0, 0.0, 1.0, 1.0)
            self.set_viewport(define_viewport, to_save)
            saved_viewport = define_viewport.strip()

        view_img = raw_img
        crop_px: tuple[int, int, int, int] = (0, 0, w, h)
        if active_box is not None:
            x1, y1, x2, y2 = active_box
            px1 = max(0, min(w - 1, int(round(x1 * w))))
            py1 = max(0, min(h - 1, int(round(y1 * h))))
            px2 = max(px1 + 1, min(w, int(round(x2 * w))))
            py2 = max(py1 + 1, min(h, int(round(y2 * h))))
            crop_px = (px1, py1, px2, py2)
            view_img = raw_img.crop(crop_px)

        resample = Image.Resampling.NEAREST if nearest else Image.Resampling.LANCZOS
        if scale and abs(float(scale) - 1.0) > 1e-3:
            sc = max(0.25, min(6.0, float(scale)))
            view_img = view_img.resize(
                (max(1, int(round(view_img.width * sc))), max(1, int(round(view_img.height * sc)))),
                resample,
            )
        if max_width and max_width > 0 and view_img.width > max_width:
            ratio = float(max_width) / float(view_img.width)
            view_img = view_img.resize(
                (int(max_width), max(1, int(round(view_img.height * ratio)))),
                resample,
            )

        if grid:
            view_img = draw_normalized_grid(view_img)

        # Always persist a lightweight compressed view on disk (even when inline=False),
        # while latest_raw.png stays strictly lossless PNG for from_last_raw zooms.
        encoded_bytes, mime_type, ext = encode_compressed_image(
            view_img, fmt=inline_format, quality=inline_quality
        )
        view_stem = "latest_crop" if active_box is not None else "latest_view"
        view_file = self.out_dir / f"{view_stem}.{ext}"
        view_file.write_bytes(encoded_bytes)

        cap_id = self._next_id()
        rec = CaptureRecord(
            capture_id=cap_id,
            hwnd=int(hwnd),
            pid=int(pid),
            process=process,
            title=title,
            client_rect=tuple(int(v) for v in client_rect),  # type: ignore[arg-type]
            dpi=int(dpi),
            crop_px=crop_px,
            view_size=(view_img.width, view_img.height),
            raw_path=str(self.raw_file.resolve()),
            image_path=str(view_file.resolve()),
            timestamp=time.time(),
        )
        self._records[cap_id] = rec
        self._latest_id = cap_id
        # Evict oldest records
        while len(self._records) > MAX_CACHE_RECORDS:
            oldest = next(iter(self._records))
            if oldest == self._latest_id:
                break
            del self._records[oldest]

        inline_bytes: Optional[bytes] = encoded_bytes if inline else None
        inline_mime: Optional[str] = mime_type if inline else None

        l, t, cw, ch = rec.client_rect
        meta: dict[str, Any] = {
            "capture_id": cap_id,
            "process": process,
            "title": title,
            "foreground": foreground,
            "client_rect": {"left": l, "top": t, "width": cw, "height": ch},
            "dpi": int(dpi),
            "backend": backend,
            "from_last_raw": from_last_raw,
            "black_frame": black,
            "frame_hash": frame_hash,
            "diff_pct": diff_pct,
            "crop_px": list(crop_px),
            "view_size": [view_img.width, view_img.height],
            "raw_path": rec.raw_path,
            "image_path": rec.image_path,
            "view_bytes": len(encoded_bytes),
            "view_mime": mime_type,
            "inline_sent": bool(inline_bytes),
            "inline_bytes": len(inline_bytes) if inline_bytes else 0,
            "inline_mime": inline_mime,
            "warnings": warnings,
        }
        if used_viewport:
            meta["viewport"] = used_viewport
        if saved_viewport:
            meta["defined_viewport"] = saved_viewport
        return meta, inline_bytes, inline_mime

    def _validate_record(
        self,
        hwnd: int,
        capture_id: Optional[str],
        current_client_box: tuple[int, int, int, int],
        current_dpi: int,
    ) -> CaptureRecord:
        if self._latest_id is None:
            raise PilotError(
                "No capture exists yet. Call game_snap before using capture_id or scope='image'.",
                code="INVALID_INPUT",
            )
        if capture_id:
            if capture_id != self._latest_id:
                raise PilotError(
                    f"Stale capture_id '{capture_id}' (latest is '{self._latest_id}'). "
                    "Re-capture with game_snap before clicking.",
                    code="STALE_CAPTURE_ID",
                    details={"given": capture_id, "latest": self._latest_id},
                )
            rec = self._records[capture_id]
        else:
            rec = self._records[self._latest_id]

        if rec.hwnd != hwnd:
            raise PilotError(
                f"Capture '{rec.capture_id}' belongs to a different window (hwnd={rec.hwnd}, target={hwnd}).",
                code="FRAME_GEOMETRY_CHANGED",
                details={"capture_hwnd": rec.hwnd, "target_hwnd": hwnd},
            )
        if rec.client_rect != current_client_box or rec.dpi != current_dpi:
            raise PilotError(
                "Window moved, resized, or changed DPI since the capture. Re-capture with game_snap.",
                code="FRAME_GEOMETRY_CHANGED",
                details={
                    "capture_client_rect": list(rec.client_rect),
                    "current_client_rect": list(current_client_box),
                    "capture_dpi": rec.dpi,
                    "current_dpi": current_dpi,
                },
            )
        return rec

    def resolve_point(
        self,
        hwnd: int,
        x: float,
        y: float,
        *,
        scope: str = "normalized",
        capture_id: Optional[str] = None,
        current_client_box: tuple[int, int, int, int],
        current_dpi: int = 96,
    ) -> tuple[int, int]:
        """Map (x, y) in 'normalized' or 'image' scope to physical virtual-desktop pixels."""
        sc = (scope or "normalized").strip().lower()
        cl, ct, cw, ch = current_client_box

        if sc == "image":
            rec = self._validate_record(hwnd, capture_id, current_client_box, current_dpi)
            vw, vh = rec.view_size
            if x < 0 or y < 0 or x >= vw or y >= vh:
                raise PilotError(
                    f"Image coordinate ({x}, {y}) out of bounds for view_size [{vw}, {vh}].",
                    code="INVALID_INPUT",
                    details={"x": x, "y": y, "view_size": [vw, vh]},
                )
            cx1, cy1, cx2, cy2 = rec.crop_px
            crop_w = max(1, cx2 - cx1)
            crop_h = max(1, cy2 - cy1)
            fx = (float(x) / max(1, vw - 1)) if vw > 1 else 0.0
            fy = (float(y) / max(1, vh - 1)) if vh > 1 else 0.0
            local_x = cx1 + int(round(fx * max(0, crop_w - 1)))
            local_y = cy1 + int(round(fy * max(0, crop_h - 1)))
            return cl + local_x, ct + local_y

        if sc == "normalized":
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise PilotError(
                    f"Normalized coordinates must be in [0.0, 1.0], got ({x}, {y}).",
                    code="INVALID_INPUT",
                )
            if capture_id:
                rec = self._validate_record(hwnd, capture_id, current_client_box, current_dpi)
                cx1, cy1, cx2, cy2 = rec.crop_px
                crop_w = max(1, cx2 - cx1)
                crop_h = max(1, cy2 - cy1)
                local_x = cx1 + int(round(float(x) * max(0, crop_w - 1)))
                local_y = cy1 + int(round(float(y) * max(0, crop_h - 1)))
                return cl + local_x, ct + local_y
            # No capture_id: backwards-compatible mapping across full current client area
            return (
                cl + int(round(float(x) * max(0, cw - 1))),
                ct + int(round(float(y) * max(0, ch - 1))),
            )

        raise PilotError(
            f"Unsupported coordinate scope '{scope}'. Use 'normalized' or 'image'.",
            code="INVALID_INPUT",
        )
