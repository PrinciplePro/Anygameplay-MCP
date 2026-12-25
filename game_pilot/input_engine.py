"""Low-level SendInput engine with safety tracking, UIPI diagnostics, and action runner."""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import os
import time
from typing import Any, Callable, Optional

from .errors import PilotError
from .keys import (
    BUTTON_SPECS,
    get_shift_scancode,
    normalize_button,
    resolve_key,
)
from .win32_api import (
    SM_CXVIRTUALSCREEN,
    SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
    ensure_foreground,
    guard_abort,
    is_current_process_elevated,
    is_process_elevated,
    user32,
)

# ---------------------------------------------------------------------------
# Win32 SendInput Structures (x64-safe alignment)
# ---------------------------------------------------------------------------
ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT

MAX_HOLD_MS = int(os.environ.get("GAME_PILOT_MAX_HOLD_MS", "2500"))
MAX_LOOK_DELTA = int(os.environ.get("GAME_PILOT_MAX_LOOK", "4000"))

_held_keys: set[tuple[int, bool]] = set()
_held_buttons: set[str] = set()
_release_hooks: list[Callable[[], Any]] = []  # seam for future Phase 4 gamepad zeroing


def register_release_hook(hook: Callable[[], Any]) -> None:
    if hook not in _release_hooks:
        _release_hooks.append(hook)


def _send_inputs(inputs: list[INPUT], target_pid: Optional[int] = None) -> None:
    if not inputs:
        return
    arr_type = INPUT * len(inputs)
    arr = arr_type(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        err = ctypes.get_last_error()
        if target_pid is not None:
            target_elev = is_process_elevated(target_pid)
            self_elev = is_current_process_elevated()
            if target_elev is True and not self_elev:
                raise PilotError(
                    f"SendInput blocked by Windows UIPI (sent={sent}/{len(inputs)}, err={err}). "
                    "Target game runs as Administrator; restart your MCP host elevated.",
                    code="SENDINPUT_BLOCKED_UIPI",
                    details={"win32_error": err, "target_elevated": True, "self_elevated": False},
                )
        raise PilotError(
            f"SendInput failed (sent={sent}/{len(inputs)}, err={err}). "
            "Game may run as Administrator or block synthetic input.",
            code="SENDINPUT_FAILED",
            details={"win32_error": err},
        )


def _make_key_sc(sc: int, extended: bool, key_up: bool) -> INPUT:
    flags = KEYEVENTF_SCANCODE
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    return INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(wVk=0, wScan=sc, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _make_mouse_btn(button: str, is_down: bool) -> INPUT:
    down_f, up_f, data = BUTTON_SPECS[button]
    return INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, data, down_f if is_down else up_f, 0, 0)),
    )


def key_down_sc(key: str, target_pid: Optional[int] = None) -> tuple[int, bool]:
    sc, ext, _ = resolve_key(key)
    _send_inputs([_make_key_sc(sc, ext, key_up=False)], target_pid=target_pid)
    _held_keys.add((sc, ext))
    return sc, ext


def key_up_sc(key: str) -> tuple[int, bool]:
    sc, ext, _ = resolve_key(key)
    _send_inputs([_make_key_sc(sc, ext, key_up=True)])
    _held_keys.discard((sc, ext))
    return sc, ext


def send_unicode_char(ch: str, target_pid: Optional[int] = None) -> None:
    code = ord(ch)
    _send_inputs(
        [
            INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUT_UNION(ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)),
            ),
            INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
                ),
            ),
        ],
        target_pid=target_pid,
    )


def release_all() -> dict[str, Any]:
    """Release every tracked held key, mouse button, and registered release hook."""
    released_keys = list(_held_keys)
    released_buttons = list(_held_buttons)
    for sc, ext in released_keys:
        try:
            _send_inputs([_make_key_sc(sc, ext, key_up=True)])
        except Exception:
            pass
    _held_keys.clear()
    for btn in released_buttons:
        try:
            _send_inputs([_make_mouse_btn(btn, is_down=False)])
        except Exception:
            pass
    _held_buttons.clear()
    hook_errors = 0
    for hook in list(_release_hooks):
        try:
            hook()
        except Exception:
            hook_errors += 1
    result: dict[str, Any] = {
        "released_keys": len(released_keys),
        "released_buttons": len(released_buttons),
    }
    if hook_errors:
        result["hook_errors"] = hook_errors
    return result


atexit.register(release_all)


def key_hold_sc(keys: list[str], hold_ms: int, target_pid: Optional[int] = None) -> None:
    if not keys:
        raise PilotError("No keys specified.", code="INVALID_INPUT")
    hold_ms = max(10, min(int(hold_ms), MAX_HOLD_MS))
    resolved = [resolve_key(k) for k in keys]
    shift_sc = get_shift_scancode()
    pressed: list[tuple[int, bool]] = []
    try:
        for sc, ext, needs_shift in resolved:
            if needs_shift and (shift_sc, False) not in pressed:
                _send_inputs([_make_key_sc(shift_sc, False, key_up=False)], target_pid=target_pid)
                _held_keys.add((shift_sc, False))
                pressed.append((shift_sc, False))
            if (sc, ext) not in pressed:
                _send_inputs([_make_key_sc(sc, ext, key_up=False)], target_pid=target_pid)
                _held_keys.add((sc, ext))
                pressed.append((sc, ext))
        deadline = time.perf_counter() + (hold_ms / 1000.0)
        while time.perf_counter() < deadline:
            guard_abort(release_all)
            time.sleep(min(0.02, max(0.001, deadline - time.perf_counter())))
    finally:
        for sc, ext in reversed(pressed):
            try:
                _send_inputs([_make_key_sc(sc, ext, key_up=True)])
            except Exception:
                pass
            finally:
                _held_keys.discard((sc, ext))


def move_abs_screen(sx: int, sy: int, target_pid: Optional[int] = None) -> None:
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(2, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(2, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    ax = int(round((sx - vx) * 65535.0 / (vw - 1)))
    ay = int(round((sy - vy) * 65535.0 / (vh - 1)))
    ax = max(0, min(65535, ax))
    ay = max(0, min(65535, ay))
    _send_inputs(
        [
            INPUT(
                type=INPUT_MOUSE,
                union=_INPUT_UNION(
                    mi=MOUSEINPUT(
                        ax,
                        ay,
                        0,
                        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                        0,
                        0,
                    )
                ),
            )
        ],
        target_pid=target_pid,
    )


def move_rel_segmented(
    dx: int,
    dy: int,
    steps: int = 8,
    duration_ms: int = 120,
    target_pid: Optional[int] = None,
) -> None:
    """Relative camera look with exact integer delta conservation and constant counts/s."""
    dx = max(-MAX_LOOK_DELTA, min(MAX_LOOK_DELTA, int(dx)))
    dy = max(-MAX_LOOK_DELTA, min(MAX_LOOK_DELTA, int(dy)))
    if dx == 0 and dy == 0:
        return
    steps = max(1, min(240, int(steps)))
    dur_s = max(0.0, min(2.5, int(duration_ms) / 1000.0))
    t0 = time.perf_counter()
    sent_x = 0
    sent_y = 0
    for i in range(1, steps + 1):
        guard_abort(release_all)
        target_x = int(round(dx * i / steps))
        target_y = int(round(dy * i / steps))
        step_x = target_x - sent_x
        step_y = target_y - sent_y
        sent_x = target_x
        sent_y = target_y
        if step_x != 0 or step_y != 0:
            _send_inputs(
                [
                    INPUT(
                        type=INPUT_MOUSE,
                        union=_INPUT_UNION(mi=MOUSEINPUT(step_x, step_y, 0, MOUSEEVENTF_MOVE, 0, 0)),
                    )
                ],
                target_pid=target_pid,
            )
        if dur_s > 0 and i < steps:
            next_t = t0 + dur_s * (i / steps)
            rem = next_t - time.perf_counter()
            if rem > 0:
                time.sleep(rem)


def mouse_click_screen(
    sx: Optional[int] = None,
    sy: Optional[int] = None,
    button: str = "left",
    clicks: int = 1,
    hold_ms: int = 50,
    target_pid: Optional[int] = None,
) -> None:
    btn = normalize_button(button)
    if (sx is None) != (sy is None):
        raise PilotError("Provide both screen x and y, or neither (crosshair click).", code="INVALID_INPUT")
    if sx is not None and sy is not None:
        move_abs_screen(int(sx), int(sy), target_pid=target_pid)
        time.sleep(0.04)
    hold_s = max(0.015, min(0.5, int(hold_ms) / 1000.0))
    for i in range(max(1, min(5, int(clicks)))):
        guard_abort(release_all)
        try:
            _held_buttons.add(btn)
            _send_inputs([_make_mouse_btn(btn, is_down=True)], target_pid=target_pid)
            time.sleep(hold_s)
        finally:
            try:
                _send_inputs([_make_mouse_btn(btn, is_down=False)])
            except Exception:
                pass
            finally:
                _held_buttons.discard(btn)
        if i + 1 < clicks:
            time.sleep(0.06)


def mouse_drag_screen(
    sx1: int,
    sy1: int,
    sx2: int,
    sy2: int,
    button: str = "left",
    steps: int = 15,
    duration_ms: int = 300,
    target_pid: Optional[int] = None,
) -> None:
    btn = normalize_button(button)
    move_abs_screen(int(sx1), int(sy1), target_pid=target_pid)
    time.sleep(0.05)
    try:
        _held_buttons.add(btn)
        _send_inputs([_make_mouse_btn(btn, is_down=True)], target_pid=target_pid)
        time.sleep(0.06)
        steps = max(2, min(120, int(steps)))
        dur_s = max(0.05, min(3.0, int(duration_ms) / 1000.0))
        t0 = time.perf_counter()
        for i in range(1, steps + 1):
            guard_abort(release_all)
            cx = int(round(sx1 + (sx2 - sx1) * i / steps))
            cy = int(round(sy1 + (sy2 - sy1) * i / steps))
            move_abs_screen(cx, cy, target_pid=target_pid)
            if i < steps:
                rem = (t0 + dur_s * (i / steps)) - time.perf_counter()
                if rem > 0:
                    time.sleep(rem)
        time.sleep(0.05)
    finally:
        try:
            _send_inputs([_make_mouse_btn(btn, is_down=False)])
        except Exception:
            pass
        finally:
            _held_buttons.discard(btn)


def mouse_scroll(clicks: int, horizontal: bool = False, target_pid: Optional[int] = None) -> None:
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    delta = wintypes.DWORD(int(clicks * 120) & 0xFFFFFFFF)
    _send_inputs(
        [INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, delta.value, flag, 0, 0)))],
        target_pid=target_pid,
    )


def type_text(
    text: str,
    mode: str = "scancode",
    char_delay_ms: int = 30,
    press_enter: bool = False,
    target_pid: Optional[int] = None,
) -> None:
    delay_s = max(0.005, min(0.5, int(char_delay_ms) / 1000.0))
    for ch in text:
        guard_abort(release_all)
        if ch == "\n":
            key_hold_sc(["enter"], 40, target_pid=target_pid)
        elif ch == "\t":
            key_hold_sc(["tab"], 40, target_pid=target_pid)
        elif mode == "unicode":
            send_unicode_char(ch, target_pid=target_pid)
        else:
            key_hold_sc([ch], 35, target_pid=target_pid)
        time.sleep(delay_s)
    if press_enter:
        guard_abort(release_all)
        key_hold_sc(["enter"], 50, target_pid=target_pid)


def run_actions(
    target: str,
    actions: list[dict[str, Any]],
    resolve_point_fn: Callable[..., tuple[int, int]],
    auto_focus: bool = False,
    default_scope: str = "normalized",
    default_capture_id: str = "",
) -> dict[str, Any]:
    """Execute a validated batch of sequential actions with fail-fast focus & abort safety."""
    if not isinstance(actions, list) or len(actions) == 0:
        raise PilotError("actions must be a non-empty list.", code="INVALID_INPUT")
    if len(actions) > 40:
        raise PilotError("Maximum 40 actions per batch.", code="INVALID_INPUT")

    win = ensure_foreground(target, auto_focus=auto_focus, release_cb=release_all)
    hwnd = win["hwnd"]
    pid = win["pid"]
    executed = 0
    uses_keyboard = False

    try:
        for idx, act in enumerate(actions):
            if not isinstance(act, dict):
                raise PilotError(f"Action at step {idx} must be a dict.", code="INVALID_INPUT")
            guard_abort(release_all)
            if int(user32.GetForegroundWindow() or 0) != hwnd:
                raise PilotError(
                    f"Focus lost before step {idx} ({act.get('op')}). Aborted.",
                    code="TARGET_NOT_FOREGROUND",
                    details={"step": idx, "op": act.get("op")},
                )
            op = str(act.get("op", "")).strip().lower()
            scope = str(act.get("scope") or default_scope)
            cap_id = str(act.get("capture_id") or default_capture_id)

            if op == "wait":
                ms = max(10, min(5000, int(act.get("ms", 200))))
                deadline = time.perf_counter() + ms / 1000.0
                while time.perf_counter() < deadline:
                    guard_abort(release_all)
                    time.sleep(min(0.02, max(0.001, deadline - time.perf_counter())))
            elif op in ("key", "hold"):
                uses_keyboard = True
                raw_keys = act.get("keys")
                if raw_keys is None:
                    keys = [str(act["key"])]
                elif isinstance(raw_keys, str):
                    keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
                else:
                    keys = [str(k) for k in raw_keys]
                key_hold_sc(keys, int(act.get("ms", 80 if op == "key" else 300)), target_pid=pid)
            elif op == "move":
                uses_keyboard = True
                keys = [str(act.get("key", "w"))]
                if act.get("sprint"):
                    keys.insert(0, "shift")
                key_hold_sc(keys, int(act.get("ms", 300)), target_pid=pid)
            elif op == "look":
                move_rel_segmented(
                    int(act.get("dx", 0)),
                    int(act.get("dy", 0)),
                    steps=int(act.get("steps", 8)),
                    duration_ms=int(act.get("ms", 120)),
                    target_pid=pid,
                )
            elif op == "click":
                x = act.get("x")
                y = act.get("y")
                if (x is None) != (y is None):
                    raise PilotError(
                        f"Step {idx} click requires both x and y, or neither.",
                        code="INVALID_INPUT",
                    )
                if x is not None and y is not None:
                    sx, sy = resolve_point_fn(hwnd, float(x), float(y), scope=scope, capture_id=cap_id or None)
                    mouse_click_screen(
                        sx,
                        sy,
                        button=str(act.get("button", "left")),
                        clicks=int(act.get("clicks", 1)),
                        hold_ms=int(act.get("ms", 50)),
                        target_pid=pid,
                    )
                else:
                    mouse_click_screen(
                        None,
                        None,
                        button=str(act.get("button", "left")),
                        clicks=int(act.get("clicks", 1)),
                        hold_ms=int(act.get("ms", 50)),
                        target_pid=pid,
                    )
            elif op == "drag":
                sx1, sy1 = resolve_point_fn(
                    hwnd, float(act["x1"]), float(act["y1"]), scope=scope, capture_id=cap_id or None
                )
                sx2, sy2 = resolve_point_fn(
                    hwnd, float(act["x2"]), float(act["y2"]), scope=scope, capture_id=cap_id or None
                )
                mouse_drag_screen(
                    sx1,
                    sy1,
                    sx2,
                    sy2,
                    button=str(act.get("button", "left")),
                    steps=int(act.get("steps", 15)),
                    duration_ms=int(act.get("ms", 300)),
                    target_pid=pid,
                )
            elif op == "scroll":
                mouse_scroll(
                    int(act.get("clicks", -3)),
                    horizontal=bool(act.get("horizontal", False)),
                    target_pid=pid,
                )
            elif op == "type":
                uses_keyboard = True
                type_text(
                    str(act["text"]),
                    mode=str(act.get("mode", "scancode")),
                    char_delay_ms=int(act.get("char_delay_ms", 30)),
                    press_enter=bool(act.get("press_enter", False)),
                    target_pid=pid,
                )
            else:
                raise PilotError(
                    f"Unknown action op at step {idx}: '{op}'.",
                    code="INVALID_INPUT",
                    details={"step": idx, "op": op},
                )
            executed += 1
            gap_ms = int(act.get("after_ms", 0))
            if gap_ms > 0:
                deadline = time.perf_counter() + min(2000, gap_ms) / 1000.0
                while time.perf_counter() < deadline:
                    guard_abort(release_all)
                    time.sleep(min(0.02, max(0.001, deadline - time.perf_counter())))
    finally:
        release_all()

    return {
        "ok": True,
        "target": win["process"],
        "hwnd": hwnd,
        "pid": pid,
        "executed": executed,
        "uses_keyboard": uses_keyboard,
    }
