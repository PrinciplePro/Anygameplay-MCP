"""game_pilot — Universal Windows single-player game controller (CLI + MCP)."""

from __future__ import annotations

import ctypes
import sys

__version__ = "0.2.0"

if sys.platform != "win32":
    raise RuntimeError("game_pilot only supports Windows.")


def _enable_dpi_awareness() -> str:
    """Enable Per-Monitor-V2 DPI awareness before any window/screen queries."""
    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per_monitor_v2"
    except Exception:
        pass
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            return "per_monitor"
    except Exception:
        pass
    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            return "system"
    except Exception:
        pass
    return "unaware"


DPI_AWARENESS_MODE = _enable_dpi_awareness()

from .errors import PilotError  # noqa: E402

__all__ = ["PilotError", "__version__", "DPI_AWARENESS_MODE"]
