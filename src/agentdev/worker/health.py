"""Cross-platform machine health helpers (low OS priority and active windows)."""

from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass
from datetime import datetime

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def lower_process_priority() -> bool:
    """Lower current process priority safely on Windows or POSIX."""
    try:
        if os.name == "nt":
            windll = getattr(ctypes, "windll", None)
            if windll is None:
                return False
            handle = windll.kernel32.GetCurrentProcess()
            return bool(windll.kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
        nice_fn = getattr(os, "nice", None)
        if nice_fn is None:
            return False
        nice_fn(10)
        return True
    except OSError:
        return False


@dataclass(frozen=True)
class ActiveWindow:
    """Allowed local-hour execution window (supports overnight wrap-around)."""

    start_hour: int
    end_hour: int

    def __post_init__(self) -> None:
        if not (0 <= self.start_hour <= 23 and 0 <= self.end_hour <= 23):
            raise ValueError(
                f"ActiveWindow hours must be in 0..23, got {self.start_hour}-{self.end_hour}"
            )

    def is_within_window(self, now_local: datetime | None = None) -> bool:
        """Return True if `now_local` (or current local time) falls inside this window."""
        if self.start_hour == self.end_hour:
            return True
        hour = (now_local or datetime.now()).hour
        if self.start_hour < self.end_hour:
            return self.start_hour <= hour < self.end_hour
        # Overnight wrap-around (e.g., 22 -> 6)
        return hour >= self.start_hour or hour < self.end_hour


def parse_active_window(raw: str) -> ActiveWindow:
    """Parse `<start>-<end>` hour range (e.g., `'22-6'`, `'9-18'`)."""
    parts = (raw or "").strip().split("-")
    if len(parts) != 2:
        raise ValueError(f"Expected active window format 'START-END', got {raw!r}")
    return ActiveWindow(start_hour=int(parts[0].strip()), end_hour=int(parts[1].strip()))
