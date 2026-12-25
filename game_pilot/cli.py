"""CLI entry point preserving all original game_pilot.py subcommands + new info/viewport/auto flags."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
from typing import Optional

from .capture import VALID_BACKENDS, grab_game_frame
from .errors import PilotError
from .input_engine import (
    key_hold_sc,
    mouse_click_screen,
    mouse_drag_screen,
    mouse_scroll,
    move_rel_segmented,
    release_all,
    run_actions,
    type_text,
)
from .montage import record_game
from .server import serve_mcp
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


def _parse_crop(raw: Optional[str]) -> Optional[list[float]]:
    if not raw:
        return None
    parts = [float(p.strip()) for p in raw.split(",")]
    if len(parts) != 4:
        raise PilotError("--crop must look like 0.2,0.2,0.8,0.8", code="INVALID_INPUT")
    return parts


def build_parser() -> argparse.ArgumentParser:
    default_target = os.environ.get("GAME_PILOT_TARGET", "")
    default_out = os.environ.get("GAME_PILOT_OUT_DIR", str(Path.home() / ".game_pilot"))
    default_backend = os.environ.get("GAME_PILOT_BACKEND", "auto")

    parser = argparse.ArgumentParser(description="Universal Windows game controller (CLI + MCP)")
    parser.add_argument("--target", default=default_target, help="Target exe, title substring, pid:N, or hwnd:N")
    parser.add_argument("--out-dir", default=default_out, help="Directory to store screenshots and viewports")
    parser.add_argument("--backend", default=default_backend, choices=list(VALID_BACKENDS))
    parser.add_argument("--auto-focus", action="store_true", help="Allow bringing target window to foreground")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List visible windows")
    p_list.add_argument("--filter", default="")

    sub.add_parser("info", help="Show target window DPI, elevation/UIPI, IME, and occlusion diagnostics")

    p_snap = sub.add_parser("snap", help="Capture game client area (or zoom latest_raw.png)")
    p_snap.add_argument("--crop", default=None, help="Normalized x1,y1,x2,y2")
    p_snap.add_argument("--viewport", default="", help="Use named saved viewport")
    p_snap.add_argument("--define-viewport", default="", help="Save active crop/full box as named viewport")
    p_snap.add_argument("--from-last-raw", action="store_true", help="Crop/zoom cached latest_raw.png without recapturing")
    p_snap.add_argument("--scale", type=float, default=1.0)
    p_snap.add_argument("--max-width", type=int, default=1280)
    p_snap.add_argument("--grid", action="store_true")
    p_snap.add_argument("--nearest", action="store_true")

    p_look = sub.add_parser("look", help="Relative mouse look")
    p_look.add_argument("--dx", type=int, required=True)
    p_look.add_argument("--dy", type=int, required=True)
    p_look.add_argument("--steps", type=int, default=8)
    p_look.add_argument("--ms", type=int, default=120)

    p_move = sub.add_parser("move", help="Hold movement key")
    p_move.add_argument("--key", default="w")
    p_move.add_argument("--ms", type=int, default=300)
    p_move.add_argument("--sprint", action="store_true")

    p_key = sub.add_parser("key", help="Press key or comma-separated chord")
    p_key.add_argument("keys")
    p_key.add_argument("--ms", type=int, default=80)

    p_click = sub.add_parser("click", help="Click crosshair or normalized x,y")
    p_click.add_argument("--button", default="left", choices=["left", "right", "middle", "x1", "x2"])
    p_click.add_argument("--x", type=float, default=None)
    p_click.add_argument("--y", type=float, default=None)
    p_click.add_argument("--clicks", type=int, default=1)

    p_drag = sub.add_parser("drag", help="Drag normalized x1,y1 -> x2,y2")
    p_drag.add_argument("x1", type=float)
    p_drag.add_argument("y1", type=float)
    p_drag.add_argument("x2", type=float)
    p_drag.add_argument("y2", type=float)
    p_drag.add_argument("--button", default="left", choices=["left", "right", "middle", "x1", "x2"])
    p_drag.add_argument("--steps", type=int, default=15)
    p_drag.add_argument("--ms", type=int, default=300)

    p_scroll = sub.add_parser("scroll", help="Mouse wheel scroll")
    p_scroll.add_argument("clicks", type=int)
    p_scroll.add_argument("--horizontal", action="store_true")

    p_type = sub.add_parser("type", help="Type text into game")
    p_type.add_argument("text")
    p_type.add_argument("--mode", default="scancode", choices=["scancode", "unicode"])
    p_type.add_argument("--delay-ms", type=int, default=30)
    p_type.add_argument("--enter", action="store_true")

    p_seq = sub.add_parser("seq", help="Run JSON action sequence")
    p_seq.add_argument("json_actions")
    p_seq.add_argument("--no-snap", action="store_true")
    p_seq.add_argument("--settle-ms", type=int, default=200)
    p_seq.add_argument("--grid", action="store_true")

    p_play = sub.add_parser("play", help="Run line DSL script or parallel JSON timeline with optional Montage")
    p_play.add_argument("--script", default="", help="Inline DSL script text")
    p_play.add_argument("--script-file", default="", help="Path to DSL script file")
    p_play.add_argument("--timeline-json", default="", help="Parallel JSON timeline string")
    p_play.add_argument("--fps", type=float, default=3.0)
    p_play.add_argument("--max-frames", type=int, default=12)
    p_play.add_argument("--no-montage", action="store_true")
    p_play.add_argument("--save-mp4", action="store_true")
    p_play.add_argument("--no-presence", action="store_true")
    p_play.add_argument("--auto-release-dangling", action="store_true")

    p_rec = sub.add_parser("record", help="Observe-only timed capture into timestamped Montage")
    p_rec.add_argument("--seconds", type=float, default=3.0)
    p_rec.add_argument("--fps", type=float, default=3.0)
    p_rec.add_argument("--max-frames", type=int, default=12)
    p_rec.add_argument("--save-mp4", action="store_true")

    sub.add_parser("release", help="Release all tracked held inputs")
    sub.add_parser("mcp", help="Start MCP stdio server")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    vision = VisionStore(args.out_dir)

    def _resolve_point(hwnd: int, x: float, y: float, *, scope: str = "normalized", capture_id=None):
        box = get_client_box(hwnd)
        dpi = get_window_dpi(hwnd)
        return vision.resolve_point(
            hwnd, x, y, scope=scope, capture_id=capture_id, current_client_box=box, current_dpi=dpi
        )

    def _snap_now(*, crop=None, viewport="", define_viewport="", from_last_raw=False, scale=1.0, max_width=1280, grid=False, nearest=False):
        if from_last_raw:
            raw_img, rec = vision.load_last_raw()
            meta, _, _ = vision.process_and_store(
                raw_img,
                hwnd=rec.hwnd,
                pid=rec.pid,
                process=rec.process,
                title=rec.title,
                foreground=True,
                client_rect=rec.client_rect,
                dpi=rec.dpi,
                backend="cached_raw",
                crop=crop,
                viewport=viewport,
                define_viewport=define_viewport,
                from_last_raw=True,
                scale=scale,
                max_width=max_width,
                grid=grid,
                nearest=nearest,
                inline=False,
            )
            return meta
        win = resolve_target(args.target)
        hwnd = win["hwnd"]
        dpi = get_window_dpi(hwnd)
        cap = grab_game_frame(hwnd, backend=args.backend)
        warnings, _ = build_target_warnings(hwnd, win["pid"], include_ime=False)
        meta, _, _ = vision.process_and_store(
            cap["image"],
            hwnd=hwnd,
            pid=win["pid"],
            process=win["process"],
            title=win["title"],
            foreground=win["foreground"],
            client_rect=cap["client_box"],
            dpi=dpi,
            backend=cap["backend"],
            visibility_info=cap["visibility"],
            moved_during_capture=cap["moved_during_capture"],
            crop=crop,
            viewport=viewport,
            define_viewport=define_viewport,
            from_last_raw=False,
            scale=scale,
            max_width=max_width,
            grid=grid,
            nearest=nearest,
            inline=False,
            extra_warnings=warnings,
        )
        return meta

    try:
        if args.cmd == "mcp":
            serve_mcp(args.target, args.out_dir, args.backend)
            return 0
        if args.cmd == "list":
            print(json.dumps(list_windows(args.filter), ensure_ascii=False, indent=2))
        elif args.cmd == "info":
            win = resolve_target(args.target)
            hwnd = win["hwnd"]
            dpi = get_window_dpi(hwnd)
            warnings, extra = build_target_warnings(hwnd, win["pid"], include_ime=True)
            client_rect = None
            visibility = None
            if not win["minimized"]:
                box = get_client_box(hwnd)
                client_rect = {"left": box[0], "top": box[1], "width": box[2], "height": box[3]}
                visibility = inspect_window_visibility(hwnd, box)
            print(
                json.dumps(
                    {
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
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        elif args.cmd == "snap":
            res = _snap_now(
                crop=_parse_crop(args.crop),
                viewport=args.viewport,
                define_viewport=args.define_viewport,
                from_last_raw=args.from_last_raw,
                scale=args.scale,
                max_width=args.max_width,
                grid=args.grid,
                nearest=args.nearest,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "look":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            move_rel_segmented(args.dx, args.dy, steps=args.steps, duration_ms=args.ms, target_pid=win["pid"])
            print(json.dumps({"ok": True, "target": win["process"], "dx": args.dx, "dy": args.dy}))
        elif args.cmd == "move":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            keys = ["shift", args.key] if args.sprint else [args.key]
            key_hold_sc(keys, args.ms, target_pid=win["pid"])
            print(json.dumps({"ok": True, "target": win["process"], "keys": keys, "ms": args.ms}))
        elif args.cmd == "key":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            keys = [k.strip() for k in args.keys.split(",") if k.strip()]
            key_hold_sc(keys, args.ms, target_pid=win["pid"])
            print(json.dumps({"ok": True, "target": win["process"], "keys": keys, "ms": args.ms}))
        elif args.cmd == "click":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            if (args.x is None) != (args.y is None):
                raise PilotError("Provide both --x and --y, or neither.", code="INVALID_INPUT")
            if args.x is not None and args.y is not None:
                sx, sy = _resolve_point(win["hwnd"], args.x, args.y, scope="normalized")
                mouse_click_screen(sx, sy, button=args.button, clicks=args.clicks, target_pid=win["pid"])
            else:
                mouse_click_screen(None, None, button=args.button, clicks=args.clicks, target_pid=win["pid"])
            print(json.dumps({"ok": True, "target": win["process"]}))
        elif args.cmd == "drag":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            sx1, sy1 = _resolve_point(win["hwnd"], args.x1, args.y1, scope="normalized")
            sx2, sy2 = _resolve_point(win["hwnd"], args.x2, args.y2, scope="normalized")
            mouse_drag_screen(sx1, sy1, sx2, sy2, args.button, args.steps, args.ms, target_pid=win["pid"])
            print(json.dumps({"ok": True, "target": win["process"]}))
        elif args.cmd == "scroll":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            mouse_scroll(args.clicks, horizontal=args.horizontal, target_pid=win["pid"])
            print(json.dumps({"ok": True, "clicks": args.clicks}))
        elif args.cmd == "type":
            win = ensure_foreground(args.target, auto_focus=args.auto_focus, release_cb=release_all)
            type_text(args.text, mode=args.mode, char_delay_ms=args.delay_ms, press_enter=args.enter, target_pid=win["pid"])
            print(json.dumps({"ok": True, "target": win["process"], "chars": len(args.text)}))
        elif args.cmd == "seq":
            res = run_actions(
                args.target,
                json.loads(args.json_actions),
                resolve_point_fn=_resolve_point,
                auto_focus=args.auto_focus,
            )
            if not args.no_snap:
                time.sleep(max(0, min(3000, int(args.settle_ms))) / 1000.0)
                res["snap"] = _snap_now(grid=args.grid)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "play":
            script_text = args.script
            if args.script_file:
                script_text = Path(args.script_file).read_text(encoding="utf-8")
            res, _, _ = run_game_play(
                args.target,
                args.out_dir,
                script=script_text,
                timeline_json=args.timeline_json,
                auto_focus=args.auto_focus,
                resolve_point_fn=_resolve_point,
                montage=not args.no_montage,
                fps=args.fps,
                max_frames=args.max_frames,
                inline=False,
                save_mp4=args.save_mp4,
                use_presence=False if args.no_presence else None,
                auto_release_dangling=args.auto_release_dangling,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "record":
            win = resolve_target(args.target)
            res, _, _ = record_game(
                win,
                args.out_dir,
                seconds=args.seconds,
                fps=args.fps,
                max_frames=args.max_frames,
                inline=False,
                save_mp4=args.save_mp4,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "release":
            print(json.dumps(release_all()))
        return 0
    except PilotError as exc:
        release_all()
        print(json.dumps(exc.to_dict(), ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
