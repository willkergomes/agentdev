"""Background worker daemon, machine health helpers, and active-hours scheduling."""

from __future__ import annotations

from .daemon import TickResult, WorkerConfig, WorkerDaemon
from .health import ActiveWindow, lower_process_priority, parse_active_window

__all__ = [
    "ActiveWindow",
    "TickResult",
    "WorkerConfig",
    "WorkerDaemon",
    "lower_process_priority",
    "parse_active_window",
]
