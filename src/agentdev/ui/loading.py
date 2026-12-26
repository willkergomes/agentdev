"""Full-screen loading overlay and global button-lock guard for Streamlit UI actions."""

from __future__ import annotations

import html
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

BUSY_KEY = "ui_busy"
BUSY_LABEL_KEY = "ui_busy_label"


def is_ui_busy(session_state: Mapping[str, Any]) -> bool:
    """Return True when a UI action currently holds the global loading lock."""
    return bool(session_state.get(BUSY_KEY, False))


def button_disabled(st: Any, extra_disabled: bool = False) -> bool:
    """Return True when a button should be disabled (either caller rule or UI busy lock)."""
    return bool(extra_disabled or is_ui_busy(st.session_state))


def render_loading_overlay_html(label: str) -> str:
    """Build a translucent full-screen loading overlay + CSS lock for all Streamlit buttons."""
    safe_label = html.escape(label.strip() or "Processing action...")
    return (
        "<style>"
        ".ad-overlay{position:fixed;inset:0;z-index:999999;"
        "background:rgba(15,23,42,0.72);backdrop-filter:blur(3px);"
        "display:flex;align-items:center;justify-content:center;}"
        ".ad-card{background:#1e293b;border:1px solid #475569;border-radius:14px;"
        "padding:28px 36px;text-align:center;color:#f8fafc;max-width:440px;"
        "box-shadow:0 20px 45px rgba(0,0,0,0.45);"
        "font-family:ui-sans-serif,system-ui,sans-serif;}"
        ".ad-spin{width:38px;height:38px;border:4px solid #334155;"
        "border-top-color:#38bdf8;border-radius:50%;margin:0 auto 14px;"
        "animation:ad-rot 0.8s linear infinite;}"
        "@keyframes ad-rot{to{transform:rotate(360deg);}}"
        ".ad-title{font-size:15px;font-weight:700;margin-bottom:6px;}"
        ".ad-sub{font-size:12px;color:#94a3b8;}"
        "button,[data-testid='baseButton-primary'],[data-testid='baseButton-secondary'],"
        "[data-testid='stFormSubmitButton'] button"
        "{pointer-events:none!important;opacity:0.55!important;cursor:wait!important;}"
        "</style>"
        "<div class='ad-overlay' role='status' aria-live='polite'>"
        "<div class='ad-card'>"
        "<div class='ad-spin'></div>"
        f"<div class='ad-title'>{safe_label}</div>"
        "<div class='ad-sub'>Controls are locked while this action completes...</div>"
        "</div></div>"
    )


@contextmanager
def ui_loading_guard(st: Any, label: str) -> Iterator[None]:
    """Lock the UI, mount a full-screen loading overlay, and always release on exit."""
    st.session_state[BUSY_KEY] = True
    st.session_state[BUSY_LABEL_KEY] = label
    overlay = st.empty()
    overlay.markdown(render_loading_overlay_html(label), unsafe_allow_html=True)
    try:
        yield
    finally:
        overlay.empty()
        st.session_state[BUSY_KEY] = False
        st.session_state.pop(BUSY_LABEL_KEY, None)


def render_busy_banner_if_active(st: Any) -> None:
    """Render the loading overlay immediately at the top of the app if a lock is active."""
    if is_ui_busy(st.session_state):
        label = str(st.session_state.get(BUSY_LABEL_KEY) or "Processing action...")
        st.markdown(render_loading_overlay_html(label), unsafe_allow_html=True)
