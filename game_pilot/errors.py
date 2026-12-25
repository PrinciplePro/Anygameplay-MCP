"""Structured error definitions for game_pilot."""

from __future__ import annotations

from typing import Any, Optional


class PilotError(RuntimeError):
    """Fail-fast exception carrying a machine-readable error code and details."""

    def __init__(
        self,
        message: str,
        code: str = "PILOT_ERROR",
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details: dict[str, Any] = dict(details) if details else {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "error": str(self),
        }
        if self.details:
            payload["details"] = self.details
        return payload
