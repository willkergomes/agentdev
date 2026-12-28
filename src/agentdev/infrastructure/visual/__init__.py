"""Playwright + Vision visual UI audit adapters."""

from __future__ import annotations

from .actor_auth import (
    authenticated_playwright_capture,
    build_route_spec_context,
    perform_playwright_actor_auth,
    resolve_auth_credentials,
    wait_for_hydration,
)
from .playwright_audit import (
    PlaywrightVisualAuditAdapter,
    VisualAuditReadiness,
    check_visual_audit_readiness,
    default_playwright_capture,
)
from .ui_crawler import crawl_live_ui

__all__ = [
    "PlaywrightVisualAuditAdapter",
    "VisualAuditReadiness",
    "authenticated_playwright_capture",
    "build_route_spec_context",
    "check_visual_audit_readiness",
    "crawl_live_ui",
    "default_playwright_capture",
    "perform_playwright_actor_auth",
    "resolve_auth_credentials",
    "wait_for_hydration",
]
