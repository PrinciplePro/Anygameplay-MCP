"""Complete US-layout virtual key / ScanCode map and mouse button specs."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from .errors import PilotError

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
user32.VkKeyScanW.restype = ctypes.c_short

MAPVK_VK_TO_VSC = 0

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002

# (down_flag, up_flag, mouse_data)
BUTTON_SPECS: dict[str, tuple[int, int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}

BUTTON_ALIASES: dict[str, str] = {
    "lmb": "left",
    "rmb": "right",
    "mmb": "middle",
    "mouse4": "x1",
    "back": "x1",
    "mouse5": "x2",
    "forward": "x2",
}

VK_MAP: dict[str, int] = {
    **{chr(c): ord(chr(c).upper()) for c in range(ord("a"), ord("z") + 1)},
    **{str(d): ord(str(d)) for d in range(10)},
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    # Core control keys
    "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B,
    "space": 0x20,
    "tab": 0x09,
    "backspace": 0x08, "bs": 0x08,
    "capslock": 0x14, "caps": 0x14,
    # Modifiers
    "shift": 0xA0, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0xA2, "control": 0xA2, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0xA4, "lalt": 0xA4, "ralt": 0xA5,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "apps": 0x5D, "menu": 0x5D,
    # Navigation
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E,
    "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22,
    # System / locks
    "pause": 0x13, "break": 0x13,
    "printscreen": 0x2C, "prtsc": 0x2C,
    "scrolllock": 0x91,
    # Numpad
    **{f"numpad{d}": 0x60 + d for d in range(10)},
    **{f"num{d}": 0x60 + d for d in range(10)},
    "numlock": 0x90,
    "multiply": 0x6A, "numpad_multiply": 0x6A,
    "add": 0x6B, "numpad_add": 0x6B,
    "subtract": 0x6D, "numpad_subtract": 0x6D,
    "decimal": 0x6E, "numpad_decimal": 0x6E,
    "divide": 0x6F, "numpad_divide": 0x6F,
    # US layout OEM punctuation names
    "minus": 0xBD, "dash": 0xBD,
    "equal": 0xBB, "equals": 0xBB,
    "lbracket": 0xDB, "rbracket": 0xDD,
    "backslash": 0xDC,
    "semicolon": 0xBA,
    "apostrophe": 0xDE, "quote": 0xDE,
    "comma": 0xBC,
    "period": 0xBE, "dot": 0xBE,
    "slash": 0xBF,
    "grave": 0xC0, "backtick": 0xC0, "tilde": 0xC0,
}

# Keys that require KEYEVENTF_EXTENDEDKEY when sent as ScanCode
EXTENDED_VKS: frozenset[int] = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90,
    0xA3, 0xA5,
})


def normalize_button(button: str) -> str:
    b = button.strip().lower()
    b = BUTTON_ALIASES.get(b, b)
    if b not in BUTTON_SPECS:
        raise PilotError(
            f"Unsupported mouse button '{button}'. Use left/right/middle/x1/x2.",
            code="INVALID_INPUT",
            details={"button": button},
        )
    return b


def resolve_key(key: str) -> tuple[int, bool, bool]:
    """Return (scan_code, is_extended, needs_shift) for a key name or single character."""
    if not isinstance(key, str):
        raise PilotError(f"Key name must be a string, got {type(key).__name__}.", code="INVALID_INPUT")
    # Preserve single space character before stripping
    k = "space" if key == " " else key.strip()
    if not k:
        raise PilotError("Empty key name.", code="INVALID_INPUT")
    kl = k.lower()
    if kl in VK_MAP:
        vk = VK_MAP[kl]
        sc = int(user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC))
        if sc == 0:
            raise PilotError(
                f"Could not map key '{key}' (vk={hex(vk)}) to scan code.",
                code="INVALID_INPUT",
                details={"key": key, "vk": hex(vk)},
            )
        return sc, vk in EXTENDED_VKS, False
    if len(k) == 1:
        res = int(user32.VkKeyScanW(k))
        if res == -1:
            raise PilotError(
                f"Character {k!r} cannot be typed via ScanCode on current layout.",
                code="INVALID_INPUT",
                details={"char": k},
            )
        vk = res & 0xFF
        shift_state = (res >> 8) & 0xFF
        if shift_state & 0x06:
            raise PilotError(
                f"Character {k!r} needs Ctrl/Alt on current layout; use mode='unicode'.",
                code="INVALID_INPUT",
                details={"char": k},
            )
        sc = int(user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC))
        if sc == 0:
            raise PilotError(
                f"Could not map char {k!r} (vk={hex(vk)}) to scan code.",
                code="INVALID_INPUT",
                details={"char": k, "vk": hex(vk)},
            )
        return sc, vk in EXTENDED_VKS, bool(shift_state & 0x01)
    raise PilotError(f"Unknown key name: '{key}'.", code="INVALID_INPUT", details={"key": key})


def get_shift_scancode() -> int:
    return int(user32.MapVirtualKeyW(0xA0, MAPVK_VK_TO_VSC))
