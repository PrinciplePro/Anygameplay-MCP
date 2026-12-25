"""Dual-mode game_play engine: sequential line DSL + strict parallel JSON Timeline.

Uses winmm.timeBeginPeriod(1) (paired with timeEndPeriod(1)) and time.perf_counter()
with a <=2ms spin-wait for tight edge timing. Static validation rejects unmatched ups,
duplicate downs, and unclosed holds unless auto_release_dangling=True.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass, field
import json
import os
import time
from typing import Any, Callable, Iterator, Optional

from .errors import PilotError
from .input_engine import (
    _make_key_sc,
    _make_mouse_btn,
    _send_inputs,
    key_down_sc,
    key_up_sc,
    mouse_click_screen,
    mouse_scroll,
    move_rel_segmented,
    release_all,
    type_text,
    _held_buttons,
    _held_keys,
)
from .keys import normalize_button, resolve_key
from .montage import FrameSampler, save_montage
from .presence import get_presence_monitor
from .win32_api import ensure_foreground, guard_abort, user32

MAX_PLAY_DURATION_MS = int(os.environ.get("GAME_PILOT_MAX_PLAY_MS", "15000"))

try:
    _winmm = ctypes.WinDLL("winmm")
    _winmm.timeBeginPeriod.argtypes = (ctypes.c_uint,)
    _winmm.timeBeginPeriod.restype = ctypes.c_uint
    _winmm.timeEndPeriod.argtypes = (ctypes.c_uint,)
    _winmm.timeEndPeriod.restype = ctypes.c_uint
except Exception:
    _winmm = None


@contextmanager
def high_res_timer() -> Iterator[None]:
    """Raise Windows scheduler resolution to 1ms during playback, always restored in finally."""
    active = False
    if _winmm is not None:
        try:
            active = _winmm.timeBeginPeriod(1) == 0
        except Exception:
            active = False
    try:
        yield
    finally:
        if active and _winmm is not None:
            try:
                _winmm.timeEndPeriod(1)
            except Exception:
                pass


def sleep_until(deadline: float, check_cb: Optional[Callable[[], None]] = None) -> None:
    """Sleep accurately to perf_counter() deadline with <=2ms spin-wait and abort polling."""
    while True:
        if check_cb is not None:
            check_cb()
        rem = deadline - time.perf_counter()
        if rem <= 0:
            return
        if rem > 0.003:
            time.sleep(min(0.015, rem - 0.002))
        else:
            # Final <=2ms tight spin for accurate timeline edges
            while time.perf_counter() < deadline:
                pass
            if check_cb is not None:
                check_cb()
            return


def _split_chord(raw: str) -> list[str]:
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        raise PilotError(f"Empty key specification: '{raw}'.", code="INVALID_INPUT")
    # Validate all keys eagerly
    for p in parts:
        resolve_key(p)
    return parts


def _normalize_key_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return _split_chord(value)
    if isinstance(value, list) and value:
        out: list[str] = []
        for item in value:
            k = str(item).strip()
            resolve_key(k)
            out.append(k)
        return out
    raise PilotError("Expected a key name or non-empty list of keys.", code="INVALID_INPUT")


# ---------------------------------------------------------------------------
# Mode A: Sequential Line DSL
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DslStep:
    op: str
    args: dict[str, Any]
    line_no: int
    raw: str


def parse_dsl(
    script: str,
    *,
    max_duration_ms: int = MAX_PLAY_DURATION_MS,
    auto_release_dangling: bool = False,
) -> list[DslStep]:
    """Parse and statically validate sequential line DSL.

    Lines execute in order; use down/up pairs for overlapping/concurrent keys.
    Supported ops: down, up, tap, hold, bdown, bup, click, lmb, rmb, mmb, look,
    scroll, type, wait, shot.
    """
    if not isinstance(script, str) or not script.strip():
        raise PilotError("Play script is empty.", code="INVALID_INPUT")

    steps: list[DslStep] = []
    held_keys: set[str] = set()
    held_buttons: set[str] = set()
    est_ms = 0

    for line_no, raw_line in enumerate(script.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        op, _, rest = line.partition(" ")
        op = op.lower()
        rest = rest.strip()

        def _err(msg: str) -> PilotError:
            return PilotError(
                f"DSL line {line_no} ({line!r}): {msg}",
                code="INVALID_DSL",
                details={"line": line_no, "raw": line},
            )

        if op == "down":
            keys = _split_chord(rest)
            for k in keys:
                kl = k.lower()
                if kl in held_keys:
                    raise _err(f"key '{k}' is already down")
                held_keys.add(kl)
            steps.append(DslStep("down", {"keys": keys}, line_no, line))
        elif op == "up":
            keys = _split_chord(rest)
            for k in keys:
                kl = k.lower()
                if kl not in held_keys:
                    raise _err(f"key '{k}' is not currently down")
                held_keys.remove(kl)
            steps.append(DslStep("up", {"keys": keys}, line_no, line))
        elif op == "tap":
            parts = rest.split()
            if not parts:
                raise _err("missing key(s)")
            keys = _split_chord(parts[0])
            hold_ms = int(parts[1]) if len(parts) >= 2 else 50
            hold_ms = max(10, min(2000, hold_ms))
            est_ms += hold_ms
            steps.append(DslStep("tap", {"keys": keys, "hold_ms": hold_ms}, line_no, line))
        elif op == "hold":
            parts = rest.split()
            if len(parts) != 2:
                raise _err("usage: hold <keys> <sec>")
            keys = _split_chord(parts[0])
            sec = float(parts[1])
            if sec <= 0:
                raise _err("duration must be > 0")
            hold_ms = int(round(sec * 1000.0))
            est_ms += hold_ms
            steps.append(DslStep("hold", {"keys": keys, "hold_ms": hold_ms}, line_no, line))
        elif op == "bdown":
            btn = normalize_button(rest)
            if btn in held_buttons:
                raise _err(f"button '{btn}' is already down")
            held_buttons.add(btn)
            steps.append(DslStep("bdown", {"button": btn}, line_no, line))
        elif op == "bup":
            btn = normalize_button(rest)
            if btn not in held_buttons:
                raise _err(f"button '{btn}' is not currently down")
            held_buttons.remove(btn)
            steps.append(DslStep("bup", {"button": btn}, line_no, line))
        elif op in ("lmb", "rmb", "mmb", "click"):
            parts = rest.split()
            if op == "click":
                if parts and parts[0].lower() in ("left", "right", "middle", "x1", "x2", "lmb", "rmb", "mmb", "mouse4", "mouse5"):
                    btn = normalize_button(parts[0])
                    coord_parts = parts[1:]
                else:
                    btn = "left"
                    coord_parts = parts
            else:
                btn = normalize_button(op)
                coord_parts = parts
            args: dict[str, Any] = {"button": btn}
            if len(coord_parts) == 2:
                args["x"] = float(coord_parts[0])
                args["y"] = float(coord_parts[1])
            elif len(coord_parts) != 0:
                raise _err("expected 0 or 2 coordinates (x y)")
            est_ms += 60
            steps.append(DslStep("click", args, line_no, line))
        elif op == "look":
            parts = rest.split()
            if len(parts) not in (2, 3):
                raise _err("usage: look <dx> <dy> [sec]")
            dx, dy = int(parts[0]), int(parts[1])
            dur_ms = int(round(float(parts[2]) * 1000.0)) if len(parts) == 3 else 120
            dur_ms = max(0, min(5000, dur_ms))
            est_ms += dur_ms
            steps.append(DslStep("look", {"dx": dx, "dy": dy, "duration_ms": dur_ms}, line_no, line))
        elif op == "scroll":
            parts = rest.split()
            if len(parts) == 1:
                clicks, horiz = int(parts[0]), False
            elif len(parts) == 2:
                d = parts[0].lower()
                amt = abs(int(parts[1]))
                if d not in ("up", "down", "left", "right"):
                    raise _err("direction must be up/down/left/right")
                horiz = d in ("left", "right")
                clicks = amt if d in ("up", "right") else -amt
            else:
                raise _err("usage: scroll <clicks> | scroll <up|down|left|right> <amount>")
            steps.append(DslStep("scroll", {"clicks": clicks, "horizontal": horiz}, line_no, line))
        elif op == "type":
            if not rest:
                raise _err("missing text")
            est_ms += len(rest) * 35
            steps.append(DslStep("type", {"text": rest}, line_no, line))
        elif op == "wait":
            if not rest:
                raise _err("usage: wait <sec>")
            sec = float(rest)
            if sec < 0:
                raise _err("wait must be >= 0")
            wait_ms = int(round(sec * 1000.0))
            est_ms += wait_ms
            steps.append(DslStep("wait", {"ms": wait_ms}, line_no, line))
        elif op == "shot":
            steps.append(DslStep("shot", {}, line_no, line))
        else:
            raise _err(f"unknown DSL command '{op}'")

    if est_ms > max_duration_ms:
        raise PilotError(
            f"DSL estimated duration {est_ms}ms exceeds limit {max_duration_ms}ms.",
            code="INVALID_DSL",
            details={"estimated_ms": est_ms, "max_duration_ms": max_duration_ms},
        )

    if held_keys or held_buttons:
        if not auto_release_dangling:
            raise PilotError(
                f"Unclosed holds at end of DSL script: keys={sorted(held_keys)}, buttons={sorted(held_buttons)}. "
                "Add matching up/bup lines or pass auto_release_dangling=True.",
                code="INVALID_DSL",
                details={"dangling_keys": sorted(held_keys), "dangling_buttons": sorted(held_buttons)},
            )
        if held_keys:
            steps.append(DslStep("up", {"keys": sorted(held_keys)}, -1, "<auto-release-keys>"))
        for b in sorted(held_buttons):
            steps.append(DslStep("bup", {"button": b}, -1, "<auto-release-button>"))

    return steps


# ---------------------------------------------------------------------------
# Mode B: Strict Parallel JSON Timeline
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TimelineEdge:
    op: str  # key_up | button_up | key_down | button_down | look_delta | click | scroll | shot
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TimelineBatch:
    t_ms: int
    edges: tuple[TimelineEdge, ...]


_EDGE_ORDER = {
    "key_up": 0,
    "button_up": 1,
    "key_down": 2,
    "button_down": 3,
    "look_delta": 4,
    "click": 5,
    "scroll": 6,
    "shot": 7,
}


def compile_timeline(
    spec: dict[str, Any] | list[dict[str, Any]] | str,
    *,
    max_duration_ms: int = MAX_PLAY_DURATION_MS,
    auto_release_dangling: bool = False,
) -> tuple[int, list[TimelineBatch]]:
    """Expand & statically validate a parallel JSON timeline into ordered t_ms batches."""
    if isinstance(spec, str):
        try:
            data = json.loads(spec)
        except json.JSONDecodeError as exc:
            raise PilotError(f"Invalid timeline JSON: {exc}", code="INVALID_TIMELINE") from exc
    else:
        data = spec

    explicit_total: Optional[int] = None
    if isinstance(data, list):
        events = data
    elif isinstance(data, dict) and isinstance(data.get("events"), list):
        events = data["events"]
        if data.get("total_ms") is not None:
            explicit_total = int(data["total_ms"])
    else:
        raise PilotError(
            "timeline must be a JSON array of events or {'total_ms': int, 'events': [...]}.",
            code="INVALID_TIMELINE",
        )

    if not events:
        raise PilotError("timeline events cannot be empty.", code="INVALID_TIMELINE")
    if len(events) > 200:
        raise PilotError("Maximum 200 timeline events.", code="INVALID_TIMELINE")

    buckets: dict[int, list[TimelineEdge]] = {}
    max_t = 0

    def _add(t_ms: int, edge: TimelineEdge) -> None:
        nonlocal max_t
        if t_ms < 0:
            raise PilotError(f"Event t_ms must be >= 0, got {t_ms}.", code="INVALID_TIMELINE")
        buckets.setdefault(t_ms, []).append(edge)
        if t_ms > max_t:
            max_t = t_ms

    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            raise PilotError(f"Event {idx} must be an object.", code="INVALID_TIMELINE")
        t_ms = int(ev.get("t_ms", 0))
        if t_ms < 0:
            raise PilotError(f"Event {idx} has negative t_ms={t_ms}.", code="INVALID_TIMELINE")
        op = str(ev.get("op", "")).strip().lower()

        if op == "down":
            raw = ev.get("keys") if ev.get("keys") is not None else ev.get("key")
            for k in _normalize_key_list(raw):
                _add(t_ms, TimelineEdge("key_down", {"key": k}))
        elif op == "up":
            raw = ev.get("keys") if ev.get("keys") is not None else ev.get("key")
            for k in _normalize_key_list(raw):
                _add(t_ms, TimelineEdge("key_up", {"key": k}))
        elif op == "tap":
            raw = ev.get("keys") if ev.get("keys") is not None else ev.get("key")
            hold_ms = max(10, min(2000, int(ev.get("hold_ms", 50))))
            keys = _normalize_key_list(raw)
            for k in keys:
                _add(t_ms, TimelineEdge("key_down", {"key": k}))
                _add(t_ms + hold_ms, TimelineEdge("key_up", {"key": k}))
        elif op == "button_down":
            btn = normalize_button(str(ev.get("button", "left")))
            _add(t_ms, TimelineEdge("button_down", {"button": btn}))
        elif op == "button_up":
            btn = normalize_button(str(ev.get("button", "left")))
            _add(t_ms, TimelineEdge("button_up", {"button": btn}))
        elif op == "look":
            dx = int(ev.get("dx", 0))
            dy = int(ev.get("dy", 0))
            dur_ms = max(0, min(5000, int(ev.get("duration_ms", 120))))
            rate_hz = max(10, min(250, int(ev.get("rate_hz", 120))))
            if dx == 0 and dy == 0:
                continue
            if dur_ms == 0:
                _add(t_ms, TimelineEdge("look_delta", {"dx": dx, "dy": dy}))
            else:
                steps = max(1, min(240, int(round(dur_ms * rate_hz / 1000.0))))
                sent_x = 0
                sent_y = 0
                for i in range(1, steps + 1):
                    tx = int(round(dx * i / steps))
                    ty = int(round(dy * i / steps))
                    sdx = tx - sent_x
                    sdy = ty - sent_y
                    sent_x = tx
                    sent_y = ty
                    if sdx != 0 or sdy != 0:
                        step_t = t_ms + int(round(dur_ms * i / steps))
                        _add(step_t, TimelineEdge("look_delta", {"dx": sdx, "dy": sdy}))
        elif op == "click":
            btn = normalize_button(str(ev.get("button", "left")))
            payload: dict[str, Any] = {"button": btn}
            if ev.get("x") is not None and ev.get("y") is not None:
                payload["x"] = float(ev["x"])
                payload["y"] = float(ev["y"])
            _add(t_ms, TimelineEdge("click", payload))
        elif op == "scroll":
            _add(
                t_ms,
                TimelineEdge(
                    "scroll",
                    {"clicks": int(ev.get("clicks", -3)), "horizontal": bool(ev.get("horizontal", False))},
                ),
            )
        elif op == "shot":
            _add(t_ms, TimelineEdge("shot", {}))
        else:
            raise PilotError(
                f"Unknown timeline op '{op}' at event {idx}.",
                code="INVALID_TIMELINE",
                details={"index": idx, "op": op},
            )

    total_ms = explicit_total if explicit_total is not None else max_t
    if total_ms > max_duration_ms:
        raise PilotError(
            f"timeline total_ms={total_ms} exceeds limit {max_duration_ms}ms.",
            code="INVALID_TIMELINE",
            details={"total_ms": total_ms, "max_duration_ms": max_duration_ms},
        )
    if max_t > total_ms:
        raise PilotError(
            f"Event scheduled at t_ms={max_t} exceeds total_ms={total_ms}.",
            code="INVALID_TIMELINE",
            details={"max_event_t_ms": max_t, "total_ms": total_ms},
        )

    # Validate edge ordering & held-state transitions (ups BEFORE downs at equal t_ms)
    held_keys: set[str] = set()
    held_buttons: set[str] = set()
    batches: list[TimelineBatch] = []
    for t_ms in sorted(buckets.keys()):
        edges = sorted(buckets[t_ms], key=lambda e: _EDGE_ORDER.get(e.op, 99))
        for e in edges:
            if e.op == "key_up":
                kl = e.payload["key"].lower()
                if kl not in held_keys:
                    raise PilotError(
                        f"t_ms={t_ms}: key_up for '{e.payload['key']}' which is not down.",
                        code="INVALID_TIMELINE",
                    )
                held_keys.remove(kl)
            elif e.op == "button_up":
                b = e.payload["button"]
                if b not in held_buttons:
                    raise PilotError(
                        f"t_ms={t_ms}: button_up for '{b}' which is not down.",
                        code="INVALID_TIMELINE",
                    )
                held_buttons.remove(b)
            elif e.op == "key_down":
                kl = e.payload["key"].lower()
                if kl in held_keys:
                    raise PilotError(
                        f"t_ms={t_ms}: key_down for '{e.payload['key']}' which is already down.",
                        code="INVALID_TIMELINE",
                    )
                held_keys.add(kl)
            elif e.op == "button_down":
                b = e.payload["button"]
                if b in held_buttons:
                    raise PilotError(
                        f"t_ms={t_ms}: button_down for '{b}' which is already down.",
                        code="INVALID_TIMELINE",
                    )
                held_buttons.add(b)
        batches.append(TimelineBatch(t_ms=t_ms, edges=tuple(edges)))

    if held_keys or held_buttons:
        if not auto_release_dangling:
            raise PilotError(
                f"Dangling holds at end of timeline: keys={sorted(held_keys)}, buttons={sorted(held_buttons)}. "
                "Add matching up/button_up edges or pass auto_release_dangling=True.",
                code="INVALID_TIMELINE",
                details={"dangling_keys": sorted(held_keys), "dangling_buttons": sorted(held_buttons)},
            )
        extra = [TimelineEdge("key_up", {"key": k}) for k in sorted(held_keys)] + [
            TimelineEdge("button_up", {"button": b}) for b in sorted(held_buttons)
        ]
        if batches and batches[-1].t_ms == total_ms:
            last = batches[-1]
            batches[-1] = TimelineBatch(t_ms=total_ms, edges=tuple(sorted(list(last.edges) + extra, key=lambda e: _EDGE_ORDER.get(e.op, 99))))
        else:
            batches.append(TimelineBatch(t_ms=total_ms, edges=tuple(extra)))

    return total_ms, batches


# ---------------------------------------------------------------------------
# Live Executor (DSL + Parallel Timeline + Montage + Presence)
# ---------------------------------------------------------------------------
def _apply_timeline_batch(
    batch: TimelineBatch,
    *,
    hwnd: int,
    pid: int,
    resolve_point_fn: Optional[Callable[..., tuple[int, int]]],
    scope: str,
    capture_id: str,
    sampler: Optional[FrameSampler],
) -> None:
    """Apply a single t_ms batch, packing key/button/look_delta edges into ONE SendInput call."""
    from .input_engine import INPUT, INPUT_MOUSE, MOUSEEVENTF_MOVE, MOUSEINPUT, _INPUT_UNION

    packed: list[INPUT] = []
    added_keys: list[tuple[int, bool]] = []
    removed_keys: list[tuple[int, bool]] = []
    added_btns: list[str] = []
    removed_btns: list[str] = []
    post_actions: list[TimelineEdge] = []

    for e in batch.edges:
        if e.op == "key_up":
            sc, ext, _ = resolve_key(e.payload["key"])
            packed.append(_make_key_sc(sc, ext, key_up=True))
            removed_keys.append((sc, ext))
        elif e.op == "button_up":
            btn = e.payload["button"]
            packed.append(_make_mouse_btn(btn, is_down=False))
            removed_btns.append(btn)
        elif e.op == "key_down":
            sc, ext, _ = resolve_key(e.payload["key"])
            packed.append(_make_key_sc(sc, ext, key_up=False))
            added_keys.append((sc, ext))
        elif e.op == "button_down":
            btn = e.payload["button"]
            packed.append(_make_mouse_btn(btn, is_down=True))
            added_btns.append(btn)
        elif e.op == "look_delta":
            dx = int(e.payload["dx"])
            dy = int(e.payload["dy"])
            packed.append(
                INPUT(
                    type=INPUT_MOUSE,
                    union=_INPUT_UNION(mi=MOUSEINPUT(dx, dy, 0, MOUSEEVENTF_MOVE, 0, 0)),
                )
            )
        else:
            post_actions.append(e)

    if packed:
        _send_inputs(packed, target_pid=pid)
        for item in removed_keys:
            _held_keys.discard(item)
        for b in removed_btns:
            _held_buttons.discard(b)
        for item in added_keys:
            _held_keys.add(item)
        for b in added_btns:
            _held_buttons.add(b)

    for e in post_actions:
        if e.op == "click":
            if "x" in e.payload and "y" in e.payload and resolve_point_fn is not None:
                sx, sy = resolve_point_fn(
                    hwnd, e.payload["x"], e.payload["y"], scope=scope, capture_id=capture_id or None
                )
                mouse_click_screen(sx, sy, button=e.payload["button"], target_pid=pid)
            else:
                mouse_click_screen(None, None, button=e.payload["button"], target_pid=pid)
        elif e.op == "scroll":
            mouse_scroll(e.payload["clicks"], horizontal=e.payload["horizontal"], target_pid=pid)
        elif e.op == "shot" and sampler is not None:
            sampler.trigger_shot()


def run_game_play(
    target: str,
    out_dir: str,
    *,
    script: str = "",
    timeline_json: str = "",
    auto_focus: bool = False,
    resolve_point_fn: Optional[Callable[..., tuple[int, int]]] = None,
    scope: str = "normalized",
    capture_id: str = "",
    montage: bool = True,
    fps: float = 3.0,
    max_frames: int = 12,
    tile_width: int = 360,
    max_width: int = 1280,
    fmt: str = "webp",
    quality: int = 82,
    inline: bool = False,
    save_mp4: bool = False,
    use_presence: Optional[bool] = None,
    auto_release_dangling: bool = False,
) -> tuple[dict[str, Any], Optional[bytes], Optional[str]]:
    """Run either a sequential DSL script or a parallel JSON timeline with optional Montage."""
    has_script = bool(script and script.strip())
    has_timeline = bool(timeline_json and timeline_json.strip())
    if has_script == has_timeline:
        raise PilotError(
            "Provide exactly one of 'script' (line DSL) or 'timeline_json' (parallel JSON).",
            code="INVALID_INPUT",
        )

    # 1. Static validation BEFORE touching foreground or sending any input
    if has_script:
        dsl_steps = parse_dsl(script, auto_release_dangling=auto_release_dangling)
        mode_name = "dsl"
        batches: list[TimelineBatch] = []
        total_ms = 0
    else:
        total_ms, batches = compile_timeline(timeline_json, auto_release_dangling=auto_release_dangling)
        mode_name = "timeline"
        dsl_steps = []

    # 2. Foreground lock
    win = ensure_foreground(target, auto_focus=auto_focus, release_cb=release_all)
    hwnd = win["hwnd"]
    pid = win["pid"]

    sampler = FrameSampler(hwnd, fps=fps, max_frames=max_frames, tile_width=tile_width) if montage else None
    presence_mgr = get_presence_monitor()
    executed = 0
    uses_keyboard = False
    t0 = 0.0
    elapsed_ms = 0.0

    def _guard() -> None:
        guard_abort(release_all)
        if int(user32.GetForegroundWindow() or 0) != hwnd:
            raise PilotError(
                "Target window lost foreground during game_play. Aborted and released inputs.",
                code="TARGET_NOT_FOREGROUND",
            )

    try:
        with high_res_timer(), presence_mgr.session(enabled=use_presence):
            if sampler is not None:
                sampler.start()
            t0 = time.perf_counter()

            if mode_name == "dsl":
                for step in dsl_steps:
                    _guard()
                    op = step.op
                    a = step.args
                    if op == "down":
                        uses_keyboard = True
                        for k in a["keys"]:
                            key_down_sc(k, target_pid=pid)
                    elif op == "up":
                        for k in reversed(a["keys"]):
                            key_up_sc(k)
                    elif op in ("tap", "hold"):
                        uses_keyboard = True
                        for k in a["keys"]:
                            key_down_sc(k, target_pid=pid)
                        sleep_until(time.perf_counter() + a["hold_ms"] / 1000.0, _guard)
                        for k in reversed(a["keys"]):
                            key_up_sc(k)
                    elif op == "bdown":
                        btn = a["button"]
                        _send_inputs([_make_mouse_btn(btn, is_down=True)], target_pid=pid)
                        _held_buttons.add(btn)
                    elif op == "bup":
                        btn = a["button"]
                        _send_inputs([_make_mouse_btn(btn, is_down=False)])
                        _held_buttons.discard(btn)
                    elif op == "click":
                        if "x" in a and "y" in a and resolve_point_fn is not None:
                            sx, sy = resolve_point_fn(hwnd, a["x"], a["y"], scope=scope, capture_id=capture_id or None)
                            mouse_click_screen(sx, sy, button=a["button"], target_pid=pid)
                        else:
                            mouse_click_screen(None, None, button=a["button"], target_pid=pid)
                    elif op == "look":
                        dur_ms = int(a["duration_ms"])
                        steps_cnt = max(1, min(180, int(round(dur_ms * 120 / 1000.0)))) if dur_ms > 0 else 1
                        move_rel_segmented(a["dx"], a["dy"], steps=steps_cnt, duration_ms=dur_ms, target_pid=pid)
                    elif op == "scroll":
                        mouse_scroll(a["clicks"], horizontal=a["horizontal"], target_pid=pid)
                    elif op == "type":
                        uses_keyboard = True
                        type_text(a["text"], mode="scancode", target_pid=pid)
                    elif op == "wait":
                        sleep_until(time.perf_counter() + a["ms"] / 1000.0, _guard)
                    elif op == "shot" and sampler is not None:
                        sampler.trigger_shot()
                    executed += 1
            else:
                for batch in batches:
                    sleep_until(t0 + batch.t_ms / 1000.0, _guard)
                    if any(e.op == "key_down" for e in batch.edges):
                        uses_keyboard = True
                    _apply_timeline_batch(
                        batch,
                        hwnd=hwnd,
                        pid=pid,
                        resolve_point_fn=resolve_point_fn,
                        scope=scope,
                        capture_id=capture_id,
                        sampler=sampler,
                    )
                    executed += 1
                sleep_until(t0 + total_ms / 1000.0, _guard)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    finally:
        release_all()
        samples = sampler.stop() if sampler is not None else []

    result: dict[str, Any] = {
        "ok": True,
        "mode": mode_name,
        "target": win["process"],
        "hwnd": hwnd,
        "pid": pid,
        "executed": executed,
        "elapsed_ms": elapsed_ms,
        "uses_keyboard": uses_keyboard,
    }
    inline_bytes: Optional[bytes] = None
    inline_mime: Optional[str] = None
    if sampler is not None and samples:
        m_meta, inline_bytes, inline_mime = save_montage(
            samples,
            out_dir,
            max_width=max_width,
            fmt=fmt,
            quality=quality,
            inline=inline,
            save_mp4=save_mp4,
            fps=fps,
            title=f"play({mode_name}): {win['process']} {elapsed_ms:.0f}ms",
            filename_stem="latest_montage",
        )
        result["montage_path"] = m_meta["montage_path"]
        result["montage"] = m_meta
        if sampler.errors:
            result["sampler_errors"] = sampler.errors
    return result, inline_bytes, inline_mime
