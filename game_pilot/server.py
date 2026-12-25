"""Phase 1 MCP server (4 high-cohesion tools: game_target, game_snap, game_act, game_stop)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import time
from typing import Any, Optional

from .capture import grab_game_frame
from .debug_html import DebugHtmlLogger
from .errors import PilotError
from .input_engine import release_all, run_actions
from .montage import record_game
from .presence import get_presence_monitor
from .timeline import run_game_play
from .vision import VisionStore
from .win32_api import (
    build_target_warnings,
    ensure_foreground,
    get_client_box,
    get_window_dpi,
    inspect_window_visibility,
    list_windows,
    resolve_target,
)

# mcp 2.x renamed FastMCP -> MCPServer
try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass  # type: ignore
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore

from mcp import types as mcp_types


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _json_text(payload: dict[str, Any] | list[Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _make_content(
    payload: dict[str, Any] | list[Any],
    inline_bytes: Optional[bytes] = None,
    inline_mime: Optional[str] = None,
) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
    blocks: list[mcp_types.TextContent | mcp_types.ImageContent] = [
        mcp_types.TextContent(type="text", text=_json_text(payload))
    ]
    if inline_bytes and inline_mime:
        b64 = base64.b64encode(inline_bytes).decode("ascii")
        blocks.append(
            mcp_types.ImageContent(type="image", data=b64, mime_type=inline_mime)
        )
    return blocks


def create_server(
    default_target: str = "",
    out_dir: Optional[str] = None,
    default_backend: str = "",
) -> Any:
    """Construct and configure the Phase 1 MCP server instance."""
    resolved_out = out_dir or os.environ.get("GAME_PILOT_OUT_DIR", str(Path.home() / ".game_pilot"))
    resolved_backend = (default_backend or os.environ.get("GAME_PILOT_BACKEND", "auto")).strip().lower()
    inline_default = _parse_bool_env("GAME_PILOT_INLINE_IMAGE", True)
    inline_max_w = int(os.environ.get("GAME_PILOT_INLINE_MAX_WIDTH", "1280"))
    inline_fmt_default = os.environ.get("GAME_PILOT_INLINE_FORMAT", "webp").strip().lower()
    inline_quality_default = int(os.environ.get("GAME_PILOT_INLINE_QUALITY", "82"))

    state: dict[str, Any] = {
        "default_target": default_target.strip() or os.environ.get("GAME_PILOT_TARGET", "").strip(),
        "default_backend": resolved_backend,
    }
    vision = VisionStore(resolved_out)
    debug_log = DebugHtmlLogger()
    presence = get_presence_monitor()
    mcp = _MCPServerClass("game-pilot")

    def _tgt(target: str) -> str:
        return target.strip() or state["default_target"]

    def _resolve_point(
        hwnd: int,
        x: float,
        y: float,
        *,
        scope: str = "normalized",
        capture_id: Optional[str] = None,
    ) -> tuple[int, int]:
        box = get_client_box(hwnd)
        dpi = get_window_dpi(hwnd)
        return vision.resolve_point(
            hwnd,
            x,
            y,
            scope=scope,
            capture_id=capture_id,
            current_client_box=box,
            current_dpi=dpi,
        )

    def _do_snap(
        *,
        target: str = "",
        crop_x1: float = 0.0,
        crop_y1: float = 0.0,
        crop_x2: float = 1.0,
        crop_y2: float = 1.0,
        viewport: str = "",
        define_viewport: str = "",
        from_last_raw: bool = False,
        scale: float = 1.0,
        max_width: int = 0,
        grid: bool = False,
        nearest: bool = False,
        backend: str = "",
        inline: Optional[bool] = None,
        inline_format: str = "",
        inline_quality: int = 0,
    ) -> tuple[dict[str, Any], Optional[bytes], Optional[str]]:
        use_inline = inline_default if inline is None else bool(inline)
        use_max_w = int(max_width) if int(max_width) > 0 else inline_max_w
        use_fmt = (inline_format or inline_fmt_default).strip().lower()
        use_q = int(inline_quality) if int(inline_quality) > 0 else inline_quality_default
        use_crop: Optional[list[float]] = None
        if not (crop_x1 == 0.0 and crop_y1 == 0.0 and crop_x2 == 1.0 and crop_y2 == 1.0):
            use_crop = [crop_x1, crop_y1, crop_x2, crop_y2]

        if from_last_raw:
            raw_img, rec = vision.load_last_raw()
            return vision.process_and_store(
                raw_img,
                hwnd=rec.hwnd,
                pid=rec.pid,
                process=rec.process,
                title=rec.title,
                foreground=True,
                client_rect=rec.client_rect,
                dpi=rec.dpi,
                backend="cached_raw",
                crop=use_crop,
                viewport=viewport,
                define_viewport=define_viewport,
                from_last_raw=True,
                scale=scale,
                max_width=use_max_w,
                grid=grid,
                nearest=nearest,
                inline=use_inline,
                inline_format=use_fmt,
                inline_quality=use_q,
            )

        win = resolve_target(_tgt(target))
        hwnd = win["hwnd"]
        pid = win["pid"]
        dpi = get_window_dpi(hwnd)
        cap = grab_game_frame(hwnd, backend=backend or state["default_backend"])
        target_warnings, _ = build_target_warnings(hwnd, pid, include_ime=False)

        return vision.process_and_store(
            cap["image"],
            hwnd=hwnd,
            pid=pid,
            process=win["process"],
            title=win["title"],
            foreground=win["foreground"],
            client_rect=cap["client_box"],
            dpi=dpi,
            backend=cap["backend"],
            visibility_info=cap["visibility"],
            moved_during_capture=cap["moved_during_capture"],
            crop=use_crop,
            viewport=viewport,
            define_viewport=define_viewport,
            from_last_raw=False,
            scale=scale,
            max_width=use_max_w,
            grid=grid,
            nearest=nearest,
            inline=use_inline,
            inline_format=use_fmt,
            inline_quality=use_q,
            extra_warnings=target_warnings,
        )

    def _build_target_info(win: dict[str, Any]) -> dict[str, Any]:
        hwnd = win["hwnd"]
        pid = win["pid"]
        dpi = get_window_dpi(hwnd)
        warnings, extra = build_target_warnings(hwnd, pid, include_ime=True)
        client_rect: Optional[dict[str, int]] = None
        visibility: Optional[dict[str, Any]] = None
        if not win["minimized"]:
            try:
                box = get_client_box(hwnd)
                client_rect = {"left": box[0], "top": box[1], "width": box[2], "height": box[3]}
                visibility = inspect_window_visibility(hwnd, box)
            except PilotError:
                pass
        return {
            "ok": True,
            **win,
            "dpi": dpi,
            "scale_pct": round(dpi * 100 / 96),
            "client_rect": client_rect,
            "visibility": visibility,
            "elevated": extra["elevated"],
            "self_elevated": extra["self_elevated"],
            "ime": extra["ime"],
            "viewports": vision.list_viewports(),
            "warnings": warnings,
        }

    @mcp.tool()
    def game_target(
        action: str = "list",
        target: str = "",
        filter_text: str = "",
        viewport_name: str = "",
    ) -> str:
        """Manage target game window: action='list'|'info'|'focus'|'bind'|'viewports'|'delete_viewport'."""
        try:
            act = action.strip().lower()
            if act == "list":
                return _json_text({
                    "ok": True,
                    "default_target": state["default_target"],
                    "windows": list_windows(filter_text),
                })
            if act == "info":
                win = resolve_target(_tgt(target))
                return _json_text(_build_target_info(win))
            if act == "focus":
                win = ensure_foreground(_tgt(target), auto_focus=True, release_cb=release_all)
                return _json_text(_build_target_info(win))
            if act == "bind":
                win = resolve_target(target or state["default_target"])
                state["default_target"] = win["process"] or f"hwnd:{win['hwnd']}"
                info = _build_target_info(win)
                info["default_target"] = state["default_target"]
                return _json_text(info)
            if act == "viewports":
                return _json_text({"ok": True, "viewports": vision.list_viewports()})
            if act == "delete_viewport":
                deleted = vision.delete_viewport(viewport_name)
                return _json_text({"ok": True, "deleted": deleted, "viewport": viewport_name})
            raise PilotError(
                f"Unknown game_target action '{action}'. Use list/info/focus/bind/viewports/delete_viewport.",
                code="INVALID_INPUT",
            )
        except PilotError as exc:
            return _json_text(exc.to_dict())

    @mcp.tool()
    def game_snap(
        target: str = "",
        crop_x1: float = 0.0,
        crop_y1: float = 0.0,
        crop_x2: float = 1.0,
        crop_y2: float = 1.0,
        viewport: str = "",
        define_viewport: str = "",
        from_last_raw: bool = False,
        scale: float = 1.0,
        max_width: int = 0,
        grid: bool = False,
        nearest: bool = False,
        backend: str = "",
        inline: Optional[bool] = None,
        inline_format: str = "",
        inline_quality: int = 0,
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        """Capture game client area (or zoom cached latest_raw.png via from_last_raw=True).

        Returns metadata JSON (capture_id, client_rect, diff_pct, diagnostics, paths) plus
        an inline compressed image (WebP by default) when GAME_PILOT_INLINE_IMAGE is enabled.
        """
        try:
            meta, inline_bytes, mime = _do_snap(
                target=target,
                crop_x1=crop_x1,
                crop_y1=crop_y1,
                crop_x2=crop_x2,
                crop_y2=crop_y2,
                viewport=viewport,
                define_viewport=define_viewport,
                from_last_raw=from_last_raw,
                scale=scale,
                max_width=max_width,
                grid=grid,
                nearest=nearest,
                backend=backend,
                inline=inline,
                inline_format=inline_format,
                inline_quality=inline_quality,
            )
            return _make_content({"ok": True, **meta}, inline_bytes, mime)
        except PilotError as exc:
            return _make_content(exc.to_dict())

    @mcp.tool()
    def game_act(
        actions_json: str = "",
        op: str = "",
        target: str = "",
        auto_focus: bool = False,
        capture_id: str = "",
        scope: str = "normalized",
        x: float = -1.0,
        y: float = -1.0,
        x1: float = -1.0,
        y1: float = -1.0,
        x2: float = -1.0,
        y2: float = -1.0,
        button: str = "left",
        clicks: int = 1,
        key: str = "",
        keys: str = "",
        dx: int = 0,
        dy: int = 0,
        steps: int = 0,
        ms: int = 0,
        sprint: bool = False,
        text: str = "",
        mode: str = "scancode",
        press_enter: bool = False,
        horizontal: bool = False,
        after_snap: bool = False,
        settle_ms: int = 200,
        grid: bool = False,
        inline: Optional[bool] = None,
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        """Execute a single action (via op=...) or a JSON batch (via actions_json=[...]).

        Supports click/drag/scroll/key/hold/move/look/type/wait with capture_id freshness
        and window geometry-drift guards. scope='normalized' ([0,1]) or 'image' (pixels).
        """
        try:
            actions: list[dict[str, Any]]
            if actions_json.strip():
                parsed = json.loads(actions_json)
                if not isinstance(parsed, list):
                    raise PilotError("actions_json must decode to a JSON array.", code="INVALID_INPUT")
                actions = parsed
            elif op.strip():
                single: dict[str, Any] = {"op": op.strip().lower()}
                if single["op"] == "click":
                    single["button"] = button
                    single["clicks"] = clicks
                    if x >= 0 and y >= 0:
                        single["x"] = x
                        single["y"] = y
                    if ms > 0:
                        single["ms"] = ms
                elif single["op"] == "drag":
                    single.update({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button})
                    if steps > 0:
                        single["steps"] = steps
                    if ms > 0:
                        single["ms"] = ms
                elif single["op"] == "scroll":
                    single.update({"clicks": clicks, "horizontal": horizontal})
                elif single["op"] in ("key", "hold"):
                    if keys.strip():
                        single["keys"] = [k.strip() for k in keys.split(",") if k.strip()]
                    elif key.strip():
                        single["key"] = key.strip()
                    if ms > 0:
                        single["ms"] = ms
                elif single["op"] == "move":
                    single.update({"key": key.strip() or "w", "sprint": sprint})
                    if ms > 0:
                        single["ms"] = ms
                elif single["op"] == "look":
                    single.update({"dx": dx, "dy": dy})
                    if steps > 0:
                        single["steps"] = steps
                    if ms > 0:
                        single["ms"] = ms
                elif single["op"] == "type":
                    single.update({"text": text, "mode": mode, "press_enter": press_enter})
                    if ms > 0:
                        single["char_delay_ms"] = ms
                elif single["op"] == "wait":
                    single["ms"] = ms if ms > 0 else 200
                actions = [single]
            else:
                raise PilotError("Provide either actions_json or op.", code="INVALID_INPUT")

            with presence.session():
                res = run_actions(
                    _tgt(target),
                    actions,
                    resolve_point_fn=_resolve_point,
                    auto_focus=auto_focus,
                    default_scope=scope,
                    default_capture_id=capture_id,
                )

            # Check IME / elevation warnings if keyboard ops ran
            if res.get("uses_keyboard"):
                warnings, _ = build_target_warnings(res["hwnd"], res["pid"], include_ime=True)
                if warnings:
                    res["warnings"] = warnings

            if after_snap:
                time.sleep(max(0, min(3000, int(settle_ms))) / 1000.0)
                meta, inline_bytes, mime = _do_snap(
                    target=_tgt(target),
                    grid=grid,
                    inline=inline,
                )
                res["snap"] = meta
                debug_log.log_call("game_act", {"op": op, "actions_json": actions_json, "after_snap": True}, res, image_bytes=inline_bytes, image_path=meta.get("image_path"))
                return _make_content(res, inline_bytes, mime)

            debug_log.log_call("game_act", {"op": op, "actions_json": actions_json}, res)
            return _make_content(res)
        except json.JSONDecodeError as exc:
            err_d = PilotError(f"Invalid JSON in actions_json: {exc}", code="INVALID_INPUT").to_dict()
            debug_log.log_call("game_act", {"actions_json": actions_json}, err_d)
            return _make_content(err_d)
        except PilotError as exc:
            release_all()
            err_d = exc.to_dict()
            debug_log.log_call("game_act", {"op": op, "actions_json": actions_json}, err_d)
            return _make_content(err_d)

    @mcp.tool()
    def game_play(
        script: str = "",
        timeline_json: str = "",
        target: str = "",
        auto_focus: bool = False,
        scope: str = "normalized",
        capture_id: str = "",
        montage: bool = True,
        fps: float = 3.0,
        max_frames: int = 12,
        save_mp4: bool = False,
        presence_guard: Optional[bool] = None,
        auto_release_dangling: bool = False,
        inline: Optional[bool] = None,
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        """Run a sequential DSL script (line-based down/up/tap/hold/look/click/wait/shot) or a
        strict parallel JSON timeline (t_ms batched SendInput, ups-before-downs) with optional
        timestamped Montage capture. Does NOT overwrite game_snap's capture_id click frame.
        """
        use_inline = inline_default if inline is None else bool(inline)
        try:
            res, inline_bytes, mime = run_game_play(
                _tgt(target),
                resolved_out,
                script=script,
                timeline_json=timeline_json,
                auto_focus=auto_focus,
                resolve_point_fn=_resolve_point,
                scope=scope,
                capture_id=capture_id,
                montage=montage,
                fps=fps,
                max_frames=max_frames,
                max_width=inline_max_w,
                fmt=inline_fmt_default,
                quality=inline_quality_default,
                inline=use_inline,
                save_mp4=save_mp4,
                use_presence=presence_guard,
                auto_release_dangling=auto_release_dangling,
            )
            if res.get("uses_keyboard"):
                warnings, _ = build_target_warnings(res["hwnd"], res["pid"], include_ime=True)
                if warnings:
                    res["warnings"] = warnings
            debug_log.log_call(
                "game_play",
                {"script": script, "timeline_json": timeline_json, "montage": montage, "fps": fps},
                res,
                image_bytes=inline_bytes,
                image_path=res.get("montage_path"),
            )
            return _make_content(res, inline_bytes, mime)
        except PilotError as exc:
            release_all()
            err_d = exc.to_dict()
            debug_log.log_call("game_play", {"script": script, "timeline_json": timeline_json}, err_d)
            return _make_content(err_d)

    @mcp.tool()
    def game_record(
        seconds: float = 3.0,
        fps: float = 3.0,
        max_frames: int = 12,
        target: str = "",
        save_mp4: bool = False,
        inline: Optional[bool] = None,
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        """Observe-only timed recording returning a timestamped Montage grid (+ optional MP4)."""
        use_inline = inline_default if inline is None else bool(inline)
        try:
            win = resolve_target(_tgt(target))
            meta, inline_bytes, mime = record_game(
                win,
                resolved_out,
                seconds=seconds,
                fps=fps,
                max_frames=max_frames,
                max_width=inline_max_w,
                fmt=inline_fmt_default,
                quality=inline_quality_default,
                inline=use_inline,
                save_mp4=save_mp4,
            )
            payload = {"ok": True, **meta}
            debug_log.log_call(
                "game_record",
                {"seconds": seconds, "fps": fps, "max_frames": max_frames, "target": target},
                payload,
                image_bytes=inline_bytes,
                image_path=meta.get("montage_path"),
            )
            return _make_content(payload, inline_bytes, mime)
        except PilotError as exc:
            err_d = exc.to_dict()
            debug_log.log_call("game_record", {"seconds": seconds, "fps": fps}, err_d)
            return _make_content(err_d)

    @mcp.tool()
    def game_stop() -> str:
        """Emergency release of all tracked held keys, mouse buttons, and hooks."""
        return _json_text({"ok": True, **release_all()})

    # Attach internals for tests / diagnostics without polluting MCP tool surface
    mcp._game_pilot_vision = vision        # type: ignore[attr-defined]
    mcp._game_pilot_state = state          # type: ignore[attr-defined]
    mcp._game_pilot_debug_log = debug_log  # type: ignore[attr-defined]
    return mcp


def serve_mcp(default_target: str = "", out_dir: str = "", default_backend: str = "auto") -> None:
    mcp = create_server(default_target=default_target, out_dir=out_dir or None, default_backend=default_backend)
    mcp.run()
