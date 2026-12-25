"""Optional session HTML replay logger (zero files written when GAME_PILOT_DEBUG_HTML_DIR is unset)."""

from __future__ import annotations

import base64
from datetime import datetime
import html
import io
import json
import os
from pathlib import Path
import threading
from typing import Any, Optional

from PIL import Image

from .vision import encode_compressed_image


class DebugHtmlLogger:
    """Appends escaped HTML cards with embedded compressed thumbnails when debug_dir is configured."""

    def __init__(self, debug_dir: Optional[str] = None, thumb_max_width: int = 640, thumb_quality: int = 72) -> None:
        raw_dir = debug_dir if debug_dir is not None else os.environ.get("GAME_PILOT_DEBUG_HTML_DIR", "")
        self.debug_dir = raw_dir.strip()
        self.thumb_max_width = max(160, min(1280, int(thumb_max_width)))
        self.thumb_quality = max(30, min(95, int(thumb_quality)))
        self._lock = threading.Lock()
        self._file: Optional[Path] = None

    @property
    def enabled(self) -> bool:
        return bool(self.debug_dir)

    @property
    def log_path(self) -> Optional[str]:
        return str(self._file.resolve()) if self._file is not None else None

    def _ensure_file(self) -> Path:
        if self._file is None:
            d = Path(self.debug_dir)
            d.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self._file = d / f"session_{stamp}.html"
            header = (
                "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                f"<title>game-pilot session {html.escape(stamp)}</title>"
                "<style>"
                "body{font-family:system-ui,Segoe UI,sans-serif;background:#111;color:#e6e6e6;margin:16px}"
                ".card{background:#1b1b1e;border:1px solid #333;border-radius:8px;padding:12px;margin:12px 0}"
                ".hdr{display:flex;justify-content:space-between;color:#9cd;font-weight:600;margin-bottom:6px}"
                "pre{background:#121214;padding:8px;border-radius:4px;overflow:auto;font-size:12px;max-height:220px}"
                "img{max-width:100%;border:1px solid #444;border-radius:4px;margin-top:8px}"
                "</style></head><body>"
                f"<h1>game-pilot session {html.escape(stamp)}</h1>\n"
            )
            self._file.write_text(header, encoding="utf-8")
        return self._file

    def _make_thumb_data_uri(
        self,
        image_bytes: Optional[bytes] = None,
        image_path: Optional[str] = None,
    ) -> Optional[str]:
        try:
            if image_bytes:
                with Image.open(io.BytesIO(image_bytes)) as im:
                    rgb = im.convert("RGB")
            elif image_path and Path(image_path).exists():
                with Image.open(image_path) as im:
                    rgb = im.convert("RGB")
            else:
                return None
            if rgb.width > self.thumb_max_width:
                ratio = self.thumb_max_width / float(rgb.width)
                rgb = rgb.resize(
                    (self.thumb_max_width, max(1, int(round(rgb.height * ratio)))),
                    Image.Resampling.BILINEAR,
                )
            data, mime, _ = encode_compressed_image(rgb, fmt="webp", quality=self.thumb_quality)
            b64 = base64.b64encode(data).decode("ascii")
            return f"data:{mime};base64,{b64}"
        except Exception:
            return None

    def log_call(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: Any,
        *,
        image_bytes: Optional[bytes] = None,
        image_path: Optional[str] = None,
    ) -> None:
        if not self.enabled:
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        args_str = html.escape(json.dumps(args, ensure_ascii=False, indent=2, default=str))
        res_str = html.escape(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        uri = self._make_thumb_data_uri(image_bytes=image_bytes, image_path=image_path)
        img_html = f"<img src='{uri}' alt='frame'>" if uri else ""
        card = (
            "<div class='card'>"
            f"<div class='hdr'><span>{html.escape(tool_name)}</span><span>{ts}</span></div>"
            f"<div><b>args</b><pre>{args_str}</pre></div>"
            f"<div><b>result</b><pre>{res_str}</pre></div>"
            f"{img_html}"
            "</div>\n"
        )
        with self._lock:
            fp = self._ensure_file()
            with fp.open("a", encoding="utf-8") as f:
                f.write(card)
