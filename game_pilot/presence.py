"""Physical input takeover detection via hidden message-only window + Raw Input (WM_INPUT).

Never installs WH_MOUSE_LL / WH_KEYBOARD_LL low-level hooks (avoids Python GIL cursor stutter).
Synthetic SendInput events carry hDevice == 0, letting us separate physical human input cleanly.
"""

from __future__ import annotations

import atexit
from collections import deque
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import math
import os
import threading
import time
from typing import Iterator, Optional

from .win32_api import register_abort_hook, unregister_abort_hook

# ---------------------------------------------------------------------------
# Raw Input Constants & 64-bit-safe Structures
# ---------------------------------------------------------------------------
WM_INPUT = 0x00FF
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_QUIT = 0x0012

HWND_MESSAGE = ctypes.c_void_p(-3)

RIM_TYPEMOUSE = 0
RIM_TYPEKEYBOARD = 1
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100

RI_KEY_BREAK = 0x0001
MOUSE_MOVE_ABSOLUTE = 0x0001
RI_MOUSE_DOWN_OR_WHEEL_MASK = (
    0x0001  # LEFT_BUTTON_DOWN
    | 0x0004  # RIGHT_BUTTON_DOWN
    | 0x0010  # MIDDLE_BUTTON_DOWN
    | 0x0040  # BUTTON_4_DOWN
    | 0x0100  # BUTTON_5_DOWN
    | 0x0400  # WHEEL
    | 0x0800  # HWHEEL
)


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD),
        ("dwSize", wintypes.DWORD),
        ("hDevice", wintypes.HANDLE),
        ("wParam", ctypes.c_size_t),
    ]


class _RAWMOUSE_BUTTONS(ctypes.Structure):
    _fields_ = [
        ("usButtonFlags", wintypes.USHORT),
        ("usButtonData", wintypes.USHORT),
    ]


class _RAWMOUSE_UNION(ctypes.Union):
    _fields_ = [
        ("ulButtons", wintypes.ULONG),
        ("buttons", _RAWMOUSE_BUTTONS),
    ]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [
        ("usFlags", wintypes.USHORT),
        ("_pad", wintypes.USHORT),  # natural 4-byte alignment before ulButtons
        ("u", _RAWMOUSE_UNION),
        ("ulRawButtons", wintypes.ULONG),
        ("lLastX", wintypes.LONG),
        ("lLastY", wintypes.LONG),
        ("ulExtraInformation", wintypes.ULONG),
    ]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [
        ("MakeCode", wintypes.USHORT),
        ("Flags", wintypes.USHORT),
        ("Reserved", wintypes.USHORT),
        ("VKey", wintypes.USHORT),
        ("Message", wintypes.UINT),
        ("ExtraInformation", wintypes.ULONG),
    ]


class _RAWINPUT_DATA(ctypes.Union):
    _fields_ = [
        ("mouse", RAWMOUSE),
        ("keyboard", RAWKEYBOARD),
    ]


class RAWINPUT(ctypes.Structure):
    _fields_ = [
        ("header", RAWINPUTHEADER),
        ("data", _RAWINPUT_DATA),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# Pure-Logic Tracker (100% offline unit-testable)
# ---------------------------------------------------------------------------
class PhysicalInputTracker:
    """Sliding-window detector distinguishing physical input (hDevice != 0) from SendInput (hDevice == 0)."""

    def __init__(
        self,
        deadzone_px: float = 25.0,
        window_s: float = 0.35,
        grace_ms: float = 120.0,
    ) -> None:
        self.deadzone_px = max(1.0, float(deadzone_px))
        self.window_s = max(0.05, float(window_s))
        self.grace_ms = max(0.0, float(grace_ms))

        self._lock = threading.Lock()
        self._armed = False
        self._armed_at = 0.0
        self._triggered_reason: Optional[str] = None
        self._mouse_samples: deque[tuple[float, int, int]] = deque()
        self.seen_synthetic_count = 0
        self.seen_physical_count = 0

    @property
    def armed(self) -> bool:
        with self._lock:
            return self._armed

    @property
    def triggered_reason(self) -> Optional[str]:
        with self._lock:
            return self._triggered_reason

    def arm(self, now_s: Optional[float] = None) -> None:
        t = time.perf_counter() if now_s is None else float(now_s)
        with self._lock:
            self._armed = True
            self._armed_at = t
            self._triggered_reason = None
            self._mouse_samples.clear()

    def disarm(self) -> None:
        with self._lock:
            self._armed = False
            self._mouse_samples.clear()

    def reset_counters(self) -> None:
        with self._lock:
            self.seen_synthetic_count = 0
            self.seen_physical_count = 0

    def _in_grace_locked(self, now_s: float) -> bool:
        return (now_s - self._armed_at) * 1000.0 < self.grace_ms

    def on_raw_keyboard(
        self,
        hdevice: int,
        make_code: int,
        flags: int,
        vkey: int,
        now_s: Optional[float] = None,
    ) -> Optional[str]:
        t = time.perf_counter() if now_s is None else float(now_s)
        with self._lock:
            if not self._armed:
                return None
            if int(hdevice or 0) == 0:
                self.seen_synthetic_count += 1
                return None
            self.seen_physical_count += 1
            if self._triggered_reason is not None:
                return self._triggered_reason
            if self._in_grace_locked(t):
                return None
            # Ignore key-up (RI_KEY_BREAK) and bogus sentinel make codes
            if (flags & RI_KEY_BREAK) != 0:
                return None
            if make_code == 0 or make_code == 0xFF:
                return None
            self._triggered_reason = (
                f"Physical keyboard input detected (vk=0x{vkey:02X}, sc=0x{make_code:02X}). "
                "Aborted and released inputs."
            )
            return self._triggered_reason

    def on_raw_mouse(
        self,
        hdevice: int,
        us_flags: int,
        button_flags: int,
        last_x: int,
        last_y: int,
        now_s: Optional[float] = None,
    ) -> Optional[str]:
        t = time.perf_counter() if now_s is None else float(now_s)
        with self._lock:
            if not self._armed:
                return None
            if int(hdevice or 0) == 0:
                self.seen_synthetic_count += 1
                return None
            self.seen_physical_count += 1
            if self._triggered_reason is not None:
                return self._triggered_reason
            if self._in_grace_locked(t):
                return None
            if (button_flags & RI_MOUSE_DOWN_OR_WHEEL_MASK) != 0:
                self._triggered_reason = (
                    f"Physical mouse button/wheel detected (flags=0x{button_flags:04X}). "
                    "Aborted and released inputs."
                )
                return self._triggered_reason
            if (us_flags & MOUSE_MOVE_ABSOLUTE) == 0 and (last_x != 0 or last_y != 0):
                self._mouse_samples.append((t, int(last_x), int(last_y)))
                cutoff = t - self.window_s
                while self._mouse_samples and self._mouse_samples[0][0] < cutoff:
                    self._mouse_samples.popleft()
                sum_dx = sum(dx for _, dx, _ in self._mouse_samples)
                sum_dy = sum(dy for _, _, dy in self._mouse_samples)
                net = math.hypot(sum_dx, sum_dy)
                path = sum(math.hypot(dx, dy) for _, dx, dy in self._mouse_samples)
                dist = max(net, path)
                if dist >= self.deadzone_px:
                    self._triggered_reason = (
                        f"Physical mouse movement detected ({dist:.1f}px >= {self.deadzone_px:.0f}px deadzone). "
                        "Aborted and released inputs."
                    )
                    return self._triggered_reason
            return None


# ---------------------------------------------------------------------------
# Win32 Message-Only Raw Input Monitor
# ---------------------------------------------------------------------------
class RawInputPresenceMonitor:
    """Background daemon thread running a hidden HWND_MESSAGE window receiving WM_INPUT."""

    def __init__(
        self,
        deadzone_px: Optional[float] = None,
        window_s: float = 0.35,
        grace_ms: Optional[float] = None,
    ) -> None:
        dz = float(os.environ.get("GAME_PILOT_PRESENCE_DEADZONE_PX", "25")) if deadzone_px is None else deadzone_px
        gr = float(os.environ.get("GAME_PILOT_PRESENCE_GRACE_MS", "120")) if grace_ms is None else grace_ms
        self.tracker = PhysicalInputTracker(deadzone_px=dz, window_s=window_s, grace_ms=gr)
        self.enabled_default = _parse_bool_env("GAME_PILOT_PRESENCE", True)

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure_prototypes()

        self._thread: Optional[threading.Thread] = None
        self._thread_id: int = 0
        self._hwnd: int = 0
        self._ready = threading.Event()
        self._start_error: Optional[str] = None
        self._lock = threading.Lock()
        self._active_depth = 0
        self._wndproc_ref = WNDPROC(self._wnd_proc)
        self._raw_buf = ctypes.create_string_buffer(256)
        self._class_name = f"GamePilotRawInput_{os.getpid()}_{id(self)}"
        atexit.register(self.stop)

    def _configure_prototypes(self) -> None:
        u = self._user32
        k = self._kernel32
        k.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
        k.GetModuleHandleW.restype = wintypes.HMODULE
        k.GetCurrentThreadId.argtypes = ()
        k.GetCurrentThreadId.restype = wintypes.DWORD

        u.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
        u.RegisterClassExW.restype = wintypes.ATOM
        u.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
        u.UnregisterClassW.restype = wintypes.BOOL
        u.CreateWindowExW.argtypes = (
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        )
        u.CreateWindowExW.restype = wintypes.HWND
        u.DestroyWindow.argtypes = (wintypes.HWND,)
        u.DestroyWindow.restype = wintypes.BOOL
        u.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.RegisterRawInputDevices.argtypes = (ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT)
        u.RegisterRawInputDevices.restype = wintypes.BOOL
        u.GetRawInputData.argtypes = (
            wintypes.HANDLE,
            wintypes.UINT,
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.UINT),
            wintypes.UINT,
        )
        u.GetRawInputData.restype = wintypes.UINT
        u.GetMessageW.argtypes = (ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
        u.GetMessageW.restype = ctypes.c_int
        u.TranslateMessage.argtypes = (ctypes.POINTER(MSG),)
        u.TranslateMessage.restype = wintypes.BOOL
        u.DispatchMessageW.argtypes = (ctypes.POINTER(MSG),)
        u.DispatchMessageW.restype = ctypes.c_ssize_t
        u.PostQuitMessage.argtypes = (ctypes.c_int,)
        u.PostQuitMessage.restype = None
        u.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
        u.PostThreadMessageW.restype = wintypes.BOOL
        u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
        u.PostMessageW.restype = wintypes.BOOL

    def start(self, timeout_s: float = 2.0) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._start_error is None
            self._ready.clear()
            self._start_error = None
            self._thread = threading.Thread(
                target=self._pump_loop,
                name="game-pilot-rawinput",
                daemon=True,
            )
            self._thread.start()
        self._ready.wait(timeout=timeout_s)
        return self._start_error is None and self._hwnd != 0

    @property
    def start_error(self) -> Optional[str]:
        return self._start_error

    def stop(self) -> None:
        with self._lock:
            t = self._thread
            hwnd = self._hwnd
            tid = self._thread_id
        if t is None or not t.is_alive():
            return
        try:
            if hwnd:
                self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            elif tid:
                self._user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        except Exception:
            pass
        t.join(timeout=1.5)

    def _handle_wm_input(self, lparam: int) -> None:
        size = wintypes.UINT(0)
        hdr_size = ctypes.sizeof(RAWINPUTHEADER)
        res = self._user32.GetRawInputData(
            ctypes.c_void_p(lparam), RID_INPUT, None, ctypes.byref(size), hdr_size
        )
        if res == 0xFFFFFFFF or size.value == 0 or size.value < hdr_size:
            return
        if size.value > len(self._raw_buf):
            self._raw_buf = ctypes.create_string_buffer(size.value)
        got = self._user32.GetRawInputData(
            ctypes.c_void_p(lparam), RID_INPUT, self._raw_buf, ctypes.byref(size), hdr_size
        )
        if got == 0xFFFFFFFF or got < hdr_size:
            return

        ri = RAWINPUT.from_buffer_copy(self._raw_buf.raw[: ctypes.sizeof(RAWINPUT)])
        hdev = int(ri.header.hDevice or 0)
        if ri.header.dwType == RIM_TYPEKEYBOARD:
            kb = ri.data.keyboard
            self.tracker.on_raw_keyboard(hdev, int(kb.MakeCode), int(kb.Flags), int(kb.VKey))
        elif ri.header.dwType == RIM_TYPEMOUSE:
            ms = ri.data.mouse
            self.tracker.on_raw_mouse(
                hdev,
                int(ms.usFlags),
                int(ms.u.buttons.usButtonFlags),
                int(ms.lLastX),
                int(ms.lLastY),
            )

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_INPUT:
            self._handle_wm_input(lparam)
            return 0
        if msg == WM_CLOSE:
            self._user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            self._user32.PostQuitMessage(0)
            return 0
        return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _pump_loop(self) -> None:
        hinst = self._kernel32.GetModuleHandleW(None)
        self._thread_id = int(self._kernel32.GetCurrentThreadId())
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name

        atom = self._user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            self._start_error = f"RegisterClassExW failed (err={err})"
            self._ready.set()
            return

        hwnd = self._user32.CreateWindowExW(
            0, self._class_name, "game-pilot-presence", 0, 0, 0, 0, 0,
            HWND_MESSAGE, None, hinst, None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            self._start_error = f"CreateWindowExW(HWND_MESSAGE) failed (err={err})"
            self._user32.UnregisterClassW(self._class_name, hinst)
            self._ready.set()
            return

        self._hwnd = int(hwnd)
        devices = (RAWINPUTDEVICE * 2)(
            RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, hwnd),  # Generic Desktop Mouse
            RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd),  # Generic Desktop Keyboard
        )
        if not self._user32.RegisterRawInputDevices(devices, 2, ctypes.sizeof(RAWINPUTDEVICE)):
            err = ctypes.get_last_error()
            self._start_error = f"RegisterRawInputDevices failed (err={err})"
            self._user32.DestroyWindow(hwnd)
            self._hwnd = 0
            self._user32.UnregisterClassW(self._class_name, hinst)
            self._ready.set()
            return

        self._ready.set()
        msg = MSG()
        try:
            while self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = 0
            try:
                self._user32.UnregisterClassW(self._class_name, hinst)
            except Exception:
                pass

    def check_abort(self) -> Optional[str]:
        return self.tracker.triggered_reason

    @contextmanager
    def session(self, enabled: Optional[bool] = None) -> Iterator[Optional[RawInputPresenceMonitor]]:
        use = self.enabled_default if enabled is None else bool(enabled)
        if not use:
            yield None
            return
        if not self.start():
            yield None
            return
        with self._lock:
            self._active_depth += 1
            if self._active_depth == 1:
                self.tracker.arm()
                register_abort_hook(self.check_abort)
        try:
            yield self
        finally:
            with self._lock:
                self._active_depth = max(0, self._active_depth - 1)
                if self._active_depth == 0:
                    unregister_abort_hook(self.check_abort)
                    self.tracker.disarm()


_shared_monitor: Optional[RawInputPresenceMonitor] = None


def get_presence_monitor() -> RawInputPresenceMonitor:
    global _shared_monitor
    if _shared_monitor is None:
        _shared_monitor = RawInputPresenceMonitor()
    return _shared_monitor
