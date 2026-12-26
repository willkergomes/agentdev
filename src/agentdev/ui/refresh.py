"""Pure Python auto-refresh configuration helpers for the Streamlit control plane."""

from __future__ import annotations

import os
from collections.abc import Mapping

REFRESH_INTERVAL_OPTIONS: tuple[int, ...] = (5, 10, 15, 30, 60)
DEFAULT_REFRESH_SECONDS: int = 10
REFRESH_ENV_VAR: str = "AGENTDEV_UI_REFRESH_SECONDS"
_MAX_REFRESH_SECONDS: int = 3600


def resolve_default_refresh_seconds(env: Mapping[str, str] | None = None) -> int:
    """Resolve the default UI auto-refresh interval from `AGENTDEV_UI_REFRESH_SECONDS`.

    Returns `0` when explicitly set to `<= 0` (meaning auto-refresh starts disabled).
    Missing, blank, or invalid values fall back to `DEFAULT_REFRESH_SECONDS`.
    """
    source = os.environ if env is None else env
    raw = source.get(REFRESH_ENV_VAR, "").strip()
    if not raw:
        return DEFAULT_REFRESH_SECONDS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_REFRESH_SECONDS
    if parsed <= 0:
        return 0
    return max(1, min(parsed, _MAX_REFRESH_SECONDS))


def select_interval_options(default_seconds: int) -> tuple[int, ...]:
    """Return sorted unique interval choices including a custom positive default."""
    options = set(REFRESH_INTERVAL_OPTIONS)
    if default_seconds > 0:
        options.add(min(default_seconds, _MAX_REFRESH_SECONDS))
    return tuple(sorted(options))


def compute_run_every(enabled: bool, interval_seconds: int) -> int | None:
    """Compute the `run_every` value passed to `@st.fragment`."""
    if not enabled or interval_seconds <= 0:
        return None
    return interval_seconds
