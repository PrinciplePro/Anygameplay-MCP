"""Multi-backend capture engine (mss-first) with health diagnostics and safe fallback."""

from __future__ import annotations

import hashlib
from typing import Any, Optional

from PIL import Image

from .errors import PilotError
from .win32_api import get_client_box, grab_printwindow_client, inspect_window_visibility

_dxcam_cache: dict[str, Any] = {}

VALID_BACKENDS = ("auto", "mss", "printwindow", "dxcam_winrt", "dxcam_dxgi")


def is_black_frame(img: Image.Image) -> bool:
    """Fast heuristic: true if >= 99% of downsampled grayscale pixels are <= 3."""
    thumb = img.convert("L").resize((64, 36), Image.Resampling.NEAREST)
    hist = thumb.histogram()
    total = thumb.width * thumb.height
    dark = sum(hist[:4])
    return dark >= int(total * 0.99)


def compute_frame_hash(img: Image.Image) -> str:
    """Perceptual-fast exact hash on a small RGB thumbnail for FRAME_IDENTICAL detection."""
    thumb = img.convert("RGB").resize((160, 90), Image.Resampling.BILINEAR)
    return hashlib.blake2b(thumb.tobytes(), digest_size=12).hexdigest()


def _grab_mss(left: int, top: int, width: int, height: int) -> Image.Image:
    import mss  # type: ignore

    with mss.mss() as sct:
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _grab_dxcam(left: int, top: int, width: int, height: int, backend: str) -> Optional[Image.Image]:
    import dxcam  # type: ignore

    b_name = "winrt" if backend == "dxcam_winrt" else "dxgi"
    cam = _dxcam_cache.get(b_name)
    if cam is None:
        cam = dxcam.create(backend=b_name, output_color="RGB")
        _dxcam_cache[b_name] = cam
    frame = cam.grab(region=(left, top, left + width, top + height))
    if frame is None:
        return None
    return Image.fromarray(frame, mode="RGB")


def analyze_frame(
    img: Image.Image,
    prev_hash: Optional[str],
    visibility_info: Optional[dict[str, Any]] = None,
    moved_during_capture: bool = False,
) -> tuple[list[dict[str, Any]], str, bool]:
    """Return (warnings, frame_hash, black_flag) for a captured frame."""
    warnings: list[dict[str, Any]] = []
    frame_hash = compute_frame_hash(img)
    black = is_black_frame(img)

    if visibility_info:
        occ_pct = float(visibility_info.get("occluded_pct", 0.0))
        if occ_pct >= 5.0:
            by = visibility_info.get("occluded_by") or {}
            warnings.append({
                "code": "TARGET_OCCLUDED",
                "message": (
                    f"Another window covers ~{occ_pct:.1f}% of target client area "
                    f"(top occluder: '{by.get('process', '')}' / '{by.get('title', '')}')."
                ),
                "details": {"occluded_pct": occ_pct, "by": by},
            })
        off_pct = float(visibility_info.get("offscreen_pct", 0.0))
        if off_pct >= 5.0:
            warnings.append({
                "code": "TARGET_OFFSCREEN",
                "message": f"~{off_pct:.1f}% of target client area is outside virtual screen bounds.",
                "details": {"offscreen_pct": off_pct},
            })

    if moved_during_capture:
        warnings.append({
            "code": "WINDOW_MOVED_DURING_CAPTURE",
            "message": "Target window moved or resized during capture. Re-capture before clicking.",
        })

    if black:
        warnings.append({
            "code": "BLACK_FRAME",
            "message": (
                "Captured frame is almost completely black. If using exclusive fullscreen, "
                "switch the game to Borderless Windowed or try another capture backend."
            ),
        })
    elif prev_hash is not None and frame_hash == prev_hash:
        warnings.append({
            "code": "FRAME_IDENTICAL",
            "message": "Frame is identical to the previous capture (static scene or stalled capture).",
            "details": {"frame_hash": frame_hash},
        })

    return warnings, frame_hash, black


def grab_game_frame(
    hwnd: int,
    backend: str = "auto",
) -> dict[str, Any]:
    """Capture target client area with mss-first strategy and safe diagnostics."""
    b = (backend or "auto").strip().lower()
    if b not in VALID_BACKENDS:
        raise PilotError(
            f"Unknown capture backend '{backend}'. Choose one of: {', '.join(VALID_BACKENDS)}.",
            code="INVALID_INPUT",
        )

    box_before = get_client_box(hwnd)
    l, t, w, h = box_before
    vis = inspect_window_visibility(hwnd, box_before)

    img: Optional[Image.Image] = None
    used_backend = b
    fallback_notes: list[str] = []

    if b == "printwindow":
        img = grab_printwindow_client(hwnd)
        used_backend = "printwindow"
    elif b in ("dxcam_winrt", "dxcam_dxgi"):
        try:
            dx_img = _grab_dxcam(l, t, w, h, b)
            if dx_img is not None:
                img = dx_img
                used_backend = b
            else:
                fallback_notes.append(f"mss(no_new_frame_from_{b})")
        except Exception as exc:
            fallback_notes.append(f"mss(fallback_from_{b}:{type(exc).__name__})")
        if img is None:
            img = _grab_mss(l, t, w, h)
            used_backend = fallback_notes[-1]
    elif b == "mss":
        img = _grab_mss(l, t, w, h)
        used_backend = "mss"
    else:
        # backend == "auto": ALWAYS try mss first (OpenGL-safe, low latency)
        img = _grab_mss(l, t, w, h)
        used_backend = "mss"
        need_pw_fallback = is_black_frame(img) or float(vis.get("occluded_pct", 0.0)) >= 5.0
        if need_pw_fallback:
            try:
                pw_img = grab_printwindow_client(hwnd)
                if not is_black_frame(pw_img):
                    img = pw_img
                    used_backend = "printwindow(fallback_from_mss)"
                    # PrintWindow reads the target window itself, so desktop occlusion no longer corrupts pixels
                    vis = {**vis, "occluded_pct": 0.0, "occluded_by": None, "rescued_by": "printwindow"}
            except Exception as exc:
                fallback_notes.append(f"printwindow_failed:{type(exc).__name__}")

    box_after = get_client_box(hwnd)
    moved = box_after != box_before

    result: dict[str, Any] = {
        "image": img,
        "backend": used_backend,
        "client_box": box_after,
        "visibility": vis,
        "moved_during_capture": moved,
    }
    if fallback_notes:
        result["fallback_notes"] = fallback_notes
    return result
