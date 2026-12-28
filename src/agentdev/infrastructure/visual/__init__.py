"""Playwright + Vision visual UI audit adapters."""

from __future__ import annotations

from .playwright_audit import PlaywrightVisualAuditAdapter, default_playwright_capture

__all__ = ["PlaywrightVisualAuditAdapter", "default_playwright_capture"]
