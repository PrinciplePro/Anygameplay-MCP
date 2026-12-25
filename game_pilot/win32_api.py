"""64-bit-safe Win32 helpers: windows, DPI, elevation/UIPI, IME, occlusion, PrintWindow."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
from typing import Any, Callable, Optional

from PIL import Image

from .errors import PilotError

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    imm32 = ctypes.WinDLL("imm32", use_last_error=True)
except Exception:
    imm32 = None
try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except Exception:
    dwmapi = None

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20

SW_RESTORE = 9
GW_HWNDPREV = 3

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_IME_CONTROL = 0x0283
IMC_GETOPENSTATUS = 0x0005
SMTO_ABORTIFHUNG = 0x0002

DWMWA_CLOAKED = 14

PW_RENDERFULLCONTENT = 0x00000002
DIB_RGB_COLORS = 0
BI_RGB = 0
SRCCOPY = 0x00CC0020

# Primary language ID for English (LANG_ENGLISH)
LANG_ENGLISH = 0x09


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class RGBQUAD(ctypes.Structure):
    _fields_ = [
        ("rgbBlue", wintypes.BYTE),
        ("rgbGreen", wintypes.BYTE),
        ("rgbRed", wintypes.BYTE),
        ("rgbReserved", wintypes.BYTE),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", RGBQUAD * 1),
    ]


EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

# ---------------------------------------------------------------------------
# Prototypes (explicit 64-bit-safe argtypes/restype)
# ---------------------------------------------------------------------------
user32.EnumWindows.argtypes = (EnumWindowsProc, wintypes.LPARAM)
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetForegroundWindow.argtypes = ()
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.ShowWindow.restype = wintypes.BOOL
user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetClientRect.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetWindowRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
user32.ClientToScreen.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
user32.GetKeyboardLayout.restype = wintypes.HKL
user32.SendMessageTimeoutW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
)
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
user32.GetDC.argtypes = (wintypes.HWND,)
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
user32.ReleaseDC.restype = ctypes.c_int
user32.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
user32.PrintWindow.restype = wintypes.BOOL

if hasattr(user32, "GetDpiForWindow"):
    user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
    user32.GetDpiForWindow.restype = wintypes.UINT

kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetCurrentProcess.argtypes = ()
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.restype = wintypes.BOOL

advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
advapi32.OpenProcessToken.restype = wintypes.BOOL
advapi32.GetTokenInformation.argtypes = (
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
)
advapi32.GetTokenInformation.restype = wintypes.BOOL

gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = (wintypes.HDC,)
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = (
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.LPVOID,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
)
gdi32.GetDIBits.restype = ctypes.c_int

if imm32 is not None:
    imm32.ImmGetDefaultIMEWnd.argtypes = (wintypes.HWND,)
    imm32.ImmGetDefaultIMEWnd.restype = wintypes.HWND

if dwmapi is not None and hasattr(dwmapi, "DwmGetWindowAttribute"):
    dwmapi.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD)
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

# ---------------------------------------------------------------------------
# Pluggable Abort Hooks (seam for Phase 2 Raw Input Presence)
# ---------------------------------------------------------------------------
_abort_hooks: list[Callable[[], Optional[str]]] = []


def register_abort_hook(hook: Callable[[], Optional[str]]) -> None:
    if hook not in _abort_hooks:
        _abort_hooks.append(hook)


def unregister_abort_hook(hook: Callable[[], Optional[str]]) -> None:
    try:
        _abort_hooks.remove(hook)
    except ValueError:
        pass


def is_emergency_stop_pressed() -> bool:
    """Emergency stop: Ctrl+Alt+K OR Pause/Break (avoids Steam F12)."""
    ctrl = (user32.GetAsyncKeyState(0x11) & 0x8000) != 0
    alt = (user32.GetAsyncKeyState(0x12) & 0x8000) != 0
    k_key = (user32.GetAsyncKeyState(0x4B) & 0x8000) != 0
    pause = (user32.GetAsyncKeyState(0x13) & 0x8000) != 0
    return (ctrl and alt and k_key) or pause


def guard_abort(release_cb: Optional[Callable[[], Any]] = None) -> None:
    """Check emergency stop hotkey and any registered abort hooks (e.g. physical input)."""
    reason: Optional[str] = None
    code = "EMERGENCY_STOP"
    if is_emergency_stop_pressed():
        reason = "Emergency stop hotkey pressed (Ctrl+Alt+K or Pause). Released all inputs."
    else:
        for hook in list(_abort_hooks):
            msg = hook()
            if msg:
                reason = msg
                code = "USER_TAKEOVER"
                break
    if reason:
        if release_cb is not None:
            try:
                release_cb()
            except Exception:
                pass
        raise PilotError(reason, code=code)


# ---------------------------------------------------------------------------
# Process, Elevation & DPI
# ---------------------------------------------------------------------------
def get_process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _query_token_elevation(proc_handle: int) -> Optional[bool]:
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(proc_handle, TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        elevation = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            token,
            TOKEN_ELEVATION,
            ctypes.byref(elevation),
            ctypes.sizeof(elevation),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return bool(elevation.value)
    finally:
        kernel32.CloseHandle(token)


def is_current_process_elevated() -> bool:
    res = _query_token_elevation(kernel32.GetCurrentProcess())
    return bool(res)


def is_process_elevated(pid: int) -> Optional[bool]:
    if pid <= 0:
        return None
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        return _query_token_elevation(h)
    finally:
        kernel32.CloseHandle(h)


def get_window_dpi(hwnd: int) -> int:
    if hasattr(user32, "GetDpiForWindow"):
        try:
            dpi = int(user32.GetDpiForWindow(hwnd))
            if dpi > 0:
                return dpi
        except Exception:
            pass
    return 96


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    return vx, vy, vw, vh


# ---------------------------------------------------------------------------
# Window Discovery & Focus Discipline
# ---------------------------------------------------------------------------
def get_window_title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def is_window_cloaked(hwnd: int) -> bool:
    if dwmapi is None or not hasattr(dwmapi, "DwmGetWindowAttribute"):
        return False
    cloaked = wintypes.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
    )
    return hr == 0 and cloaked.value != 0


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise PilotError("GetWindowRect failed.", code="TARGET_INVALID")
    return int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)


def get_client_box(hwnd: int) -> tuple[int, int, int, int]:
    if not user32.IsWindow(hwnd):
        raise PilotError("Game window no longer exists.", code="TARGET_NOT_FOUND")
    if user32.IsIconic(hwnd):
        raise PilotError(
            "Game window is minimized. Restore it (prefer windowed/borderless).",
            code="TARGET_MINIMIZED",
        )
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise PilotError("GetClientRect failed.", code="TARGET_INVALID")
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w <= 0 or h <= 0:
        raise PilotError(f"Invalid client size: {w}x{h}.", code="TARGET_INVALID")
    pt = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        raise PilotError("ClientToScreen failed.", code="TARGET_INVALID")
    return int(pt.x), int(pt.y), w, h


def get_foreground_info() -> dict[str, Any]:
    fg = int(user32.GetForegroundWindow() or 0)
    if not fg:
        return {"hwnd": 0, "pid": 0, "process": "", "title": ""}
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    return {
        "hwnd": fg,
        "pid": int(pid.value),
        "process": get_process_name(int(pid.value)),
        "title": get_window_title(fg),
    }


def list_windows(filter_text: str = "") -> list[dict[str, Any]]:
    needle = filter_text.strip().lower()
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    out: list[dict[str, Any]] = []

    def cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or is_window_cloaked(hwnd):
            return True
        title = get_window_title(hwnd)
        if not title:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = get_process_name(int(pid.value))
        if needle and needle not in title.lower() and needle not in proc.lower():
            return True
        rect = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rect))
        out.append({
            "hwnd": int(hwnd),
            "pid": int(pid.value),
            "process": proc,
            "title": title,
            "client_w": int(rect.right - rect.left),
            "client_h": int(rect.bottom - rect.top),
            "minimized": bool(user32.IsIconic(hwnd)),
            "foreground": fg_hwnd == int(hwnd),
        })
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def resolve_target(target: str) -> dict[str, Any]:
    raw = str(target).strip()
    if not raw:
        raise PilotError(
            "Target is empty. Pass target=<exe/title/pid:N/hwnd:N> or set GAME_PILOT_TARGET.",
            code="INVALID_INPUT",
        )
    wins = list_windows("")
    low = raw.lower()
    matched: list[dict[str, Any]] = []

    if low.startswith("pid:"):
        try:
            want_pid = int(raw[4:].strip())
        except ValueError as exc:
            raise PilotError(f"Invalid pid target: '{raw}'.", code="INVALID_INPUT") from exc
        matched = [w for w in wins if w["pid"] == want_pid]
    elif low.startswith("hwnd:"):
        try:
            want_hwnd = int(raw[5:].strip(), 0)
        except ValueError as exc:
            raise PilotError(f"Invalid hwnd target: '{raw}'.", code="INVALID_INPUT") from exc
        matched = [w for w in wins if w["hwnd"] == want_hwnd]
    elif raw.isdigit():
        num = int(raw)
        matched = [w for w in wins if w["pid"] == num or w["hwnd"] == num]
        if not matched:
            matched = [w for w in wins if low in w["title"].lower() or low in w["process"].lower()]
    else:
        matched = [w for w in wins if low in w["title"].lower() or low in w["process"].lower()]

    if not matched:
        raise PilotError(
            f"No visible window matching '{raw}'. Start the game first.",
            code="TARGET_NOT_FOUND",
            details={"target": raw},
        )

    matched.sort(
        key=lambda w: (
            w["process"].lower() == low,
            w["foreground"],
            w["client_w"] * w["client_h"],
        ),
        reverse=True,
    )
    return matched[0]


def ensure_foreground(
    target: str,
    auto_focus: bool = False,
    release_cb: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    guard_abort(release_cb)
    win = resolve_target(target)
    hwnd = win["hwnd"]
    # Foreground discipline: NO-OP if already frontmost (prevents apps resetting internal focus)
    if int(user32.GetForegroundWindow() or 0) == hwnd:
        win["foreground"] = True
        return win

    if not auto_focus:
        fg = get_foreground_info()
        raise PilotError(
            f"Target '{win['process']}' ({win['title']}) is NOT foreground "
            f"(current foreground: '{fg['process']}' / '{fg['title']}'). "
            "Focus it manually or pass auto_focus=True.",
            code="TARGET_NOT_FOREGROUND",
            details={"target_process": win["process"], "foreground": fg},
        )

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    if int(user32.GetForegroundWindow() or 0) != hwnd:
        fg = get_foreground_info()
        raise PilotError(
            "SetForegroundWindow denied by Windows. Click the game window once.",
            code="FOCUS_FAILED",
            details={"target_process": win["process"], "foreground": fg},
        )
    win["foreground"] = True
    return win


# ---------------------------------------------------------------------------
# IME & UIPI Warnings
# ---------------------------------------------------------------------------
def get_window_ime_info(hwnd: int) -> dict[str, Any]:
    """Detect keyboard layout language and IME open status without blocking."""
    pid = wintypes.DWORD(0)
    tid = int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
    hkl = int(user32.GetKeyboardLayout(tid) or 0)
    lang_id = hkl & 0xFFFF
    primary_lang = lang_id & 0x3FF
    is_english = primary_lang == LANG_ENGLISH

    ime_open: Optional[bool] = None
    if imm32 is not None:
        try:
            ime_hwnd = imm32.ImmGetDefaultIMEWnd(hwnd)
            if ime_hwnd:
                result = ctypes.c_size_t(0)
                ok = user32.SendMessageTimeoutW(
                    ime_hwnd,
                    WM_IME_CONTROL,
                    IMC_GETOPENSTATUS,
                    0,
                    SMTO_ABORTIFHUNG,
                    50,
                    ctypes.byref(result),
                )
                if ok:
                    ime_open = bool(result.value)
        except Exception:
            ime_open = None

    return {
        "hkl": f"0x{hkl:08X}",
        "lang_id": f"0x{lang_id:04X}",
        "primary_lang": f"0x{primary_lang:02X}",
        "is_english": is_english,
        "ime_open": ime_open,
    }


def build_target_warnings(hwnd: int, pid: int, include_ime: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    self_elev = is_current_process_elevated()
    target_elev = is_process_elevated(pid)

    if target_elev is True and not self_elev:
        warnings.append({
            "code": "TARGET_ELEVATED_UIPI_BLOCK",
            "severity": "warning",
            "message": (
                "Target game is running as Administrator while game_pilot is not. "
                "Windows UIPI will silently block SendInput; restart your MCP client elevated."
            ),
            "details": {"target_elevated": True, "self_elevated": False},
        })

    ime = get_window_ime_info(hwnd)
    if include_ime:
        if ime["ime_open"] is True or (not ime["is_english"] and ime["ime_open"] is None):
            warnings.append({
                "code": "NON_ENGLISH_IME",
                "severity": "warning",
                "message": (
                    "Open IME or non-English keyboard layout detected on target window. "
                    "ScanCode WASD/typing may be intercepted by candidate boxes; switch to ENG (Win+Space)."
                ),
                "details": ime,
            })
        elif not ime["is_english"] and ime["ime_open"] is False:
            warnings.append({
                "code": "NON_ENGLISH_LAYOUT_SOFT",
                "severity": "info",
                "message": (
                    "Non-English keyboard layout is in closed/ENG mode (ime_open=false). "
                    "Note: Microsoft Pinyin's default Shift hotkey can accidentally toggle back to Chinese "
                    "during sprint/Shift holds; a pure US-ENG layout is recommended."
                ),
                "details": ime,
            })

    meta = {
        "elevated": target_elev,
        "self_elevated": self_elev,
        "ime": ime,
    }
    return warnings, meta


# ---------------------------------------------------------------------------
# Occlusion & Offscreen Geometry Checks (read-only Z-order walk)
# ---------------------------------------------------------------------------
def inspect_window_visibility(hwnd: int, client_box: tuple[int, int, int, int]) -> dict[str, Any]:
    l, t, w, h = client_box
    r, b = l + w, t + h
    area = max(1, w * h)

    # Offscreen check against virtual screen bounds
    vx, vy, vw, vh = get_virtual_screen_rect()
    vr, vb = vx + vw, vy + vh
    ix1, iy1 = max(l, vx), max(t, vy)
    ix2, iy2 = min(r, vr), min(b, vb)
    on_screen_area = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    offscreen_pct = round(100.0 * (area - on_screen_area) / area, 1)

    # Walk Z-order above target hwnd to estimate occlusion
    occluded_area = 0
    top_occluder: Optional[dict[str, Any]] = None
    cur = user32.GetWindow(hwnd, GW_HWNDPREV)
    steps = 0
    while cur and steps < 200:
        steps += 1
        cur_i = int(cur)
        if cur_i != hwnd and user32.IsWindowVisible(cur) and not user32.IsIconic(cur) and not is_window_cloaked(cur):
            title = get_window_title(cur)
            if title:
                wr = wintypes.RECT()
                if user32.GetWindowRect(cur, ctypes.byref(wr)):
                    ox1, oy1 = max(l, int(wr.left)), max(t, int(wr.top))
                    ox2, oy2 = min(r, int(wr.right)), min(b, int(wr.bottom))
                    if ox2 > ox1 and oy2 > oy1:
                        ov = (ox2 - ox1) * (oy2 - oy1)
                        # Ignore tiny invisible edges (< 16x16)
                        if (ox2 - ox1) >= 16 and (oy2 - oy1) >= 16:
                            occluded_area = max(occluded_area, ov)
                            if top_occluder is None:
                                opid = wintypes.DWORD(0)
                                user32.GetWindowThreadProcessId(cur, ctypes.byref(opid))
                                top_occluder = {
                                    "hwnd": cur_i,
                                    "pid": int(opid.value),
                                    "process": get_process_name(int(opid.value)),
                                    "title": title,
                                }
        cur = user32.GetWindow(cur, GW_HWNDPREV)

    occluded_pct = round(min(100.0, 100.0 * occluded_area / area), 1)
    return {
        "occluded_pct": occluded_pct,
        "occluded_by": top_occluder,
        "offscreen_pct": offscreen_pct,
    }


# ---------------------------------------------------------------------------
# PrintWindow Fallback Capture (with strict GDI cleanup)
# ---------------------------------------------------------------------------
def grab_printwindow_client(hwnd: int) -> Image.Image:
    """Capture a window via PrintWindow(PW_RENDERFULLCONTENT) and crop to its client area."""
    cl, ct, cw, ch = get_client_box(hwnd)
    wl, wt, ww, wh = get_window_rect(hwnd)
    if ww <= 0 or wh <= 0:
        raise PilotError("Invalid window rect for PrintWindow.", code="CAPTURE_FAILED")

    wnd_dc = user32.GetDC(hwnd)
    if not wnd_dc:
        raise PilotError("GetDC failed for PrintWindow.", code="CAPTURE_FAILED")
    mem_dc = None
    hbmp = None
    old_obj = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(wnd_dc)
        if not mem_dc:
            raise PilotError("CreateCompatibleDC failed.", code="CAPTURE_FAILED")
        hbmp = gdi32.CreateCompatibleBitmap(wnd_dc, ww, wh)
        if not hbmp:
            raise PilotError("CreateCompatibleBitmap failed.", code="CAPTURE_FAILED")
        old_obj = gdi32.SelectObject(mem_dc, hbmp)

        ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            raise PilotError("PrintWindow returned FALSE.", code="CAPTURE_FAILED")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = ww
        bmi.bmiHeader.biHeight = -wh  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf_size = ww * wh * 4
        buf = ctypes.create_string_buffer(buf_size)
        rows = gdi32.GetDIBits(mem_dc, hbmp, 0, wh, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if rows != wh:
            raise PilotError(f"GetDIBits failed (rows={rows}/{wh}).", code="CAPTURE_FAILED")

        full_img = Image.frombuffer("RGB", (ww, wh), buf.raw, "raw", "BGRX", 0, 1).copy()
    finally:
        if mem_dc and old_obj:
            gdi32.SelectObject(mem_dc, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, wnd_dc)

    cx1 = max(0, cl - wl)
    cy1 = max(0, ct - wt)
    cx2 = min(ww, cx1 + cw)
    cy2 = min(wh, cy1 + ch)
    if cx2 <= cx1 or cy2 <= cy1:
        return full_img
    return full_img.crop((cx1, cy1, cx2, cy2))
