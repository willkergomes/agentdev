"""Tier 0 read-only (`GET`-only) BFS live UI route & auth-form crawler."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from urllib.parse import urlsplit

import httpx

from agentdev.domain.runtime_env import verify_server_fingerprint
from agentdev.domain.ui_discovery import (
    DiscoveredAuthForm,
    DiscoveredRoute,
    UiDiscoveryReport,
    extract_html_ui_signals,
    is_auth_path,
    is_crawlable_route,
    select_suggested_audit_routes,
)


def _normalize_base_url(base_url: str) -> str:
    clean = (base_url or "").strip().rstrip("/")
    if not clean or not clean.lower().startswith(("http://", "https://")):
        raise ValueError(f"Invalid crawl base_url '{base_url}': must be http:// or https://.")
    parsed = urlsplit(clean)
    if not parsed.netloc:
        raise ValueError(f"Invalid crawl base_url '{base_url}': missing host.")
    return clean


def _normalize_seed_route(raw: str) -> str:
    clean = (raw or "").strip()
    if not clean or "{" in clean or "}" in clean:
        return ""
    path = urlsplit(clean).path or "/"
    if not path.startswith("/"):
        path = f"/{path}"
    norm = path.rstrip("/") or "/"
    return norm if is_crawlable_route(norm) else ""


def _is_html_response(resp: httpx.Response) -> bool:
    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/html" in ctype or "application/xhtml" in ctype:
        return True
    if not ctype:
        return "<html" in (resp.text or "")[:2000].lower()
    return False


def crawl_live_ui(
    base_url: str,
    *,
    seed_routes: Sequence[str] = ("/",),
    max_routes: int = 12,
    timeout_seconds: float = 10.0,
    expected_fingerprint: str = "",
    http_client: httpx.Client | None = None,
) -> UiDiscoveryReport:
    """Perform a bounded `GET`-only BFS crawl to discover routes, auth forms, and selectors."""
    norm_base = _normalize_base_url(base_url)
    limit = max(1, int(max_routes))
    queue: deque[str] = deque()
    queued: set[str] = set()
    visited: set[str] = set()

    for raw in seed_routes or ("/",):
        norm = _normalize_seed_route(raw)
        if norm and norm not in queued:
            queue.append(norm)
            queued.add(norm)
    if not queue:
        queue.append("/")
        queued.add("/")

    owns_client = http_client is None
    client = http_client or httpx.Client(follow_redirects=True, timeout=timeout_seconds)
    discovered: list[DiscoveredRoute] = []
    auth_forms: list[DiscoveredAuthForm] = []
    seen_forms: set[tuple[str, str, str, str, str]] = set()
    fingerprint_checked = False
    app_title = ""

    try:
        while queue and len(discovered) < limit:
            route = queue.popleft()
            if route in visited:
                continue
            visited.add(route)
            url = f"{norm_base}{route}"
            try:
                resp = client.get(url, follow_redirects=True, timeout=timeout_seconds)
            except httpx.RequestError:
                discovered.append(
                    DiscoveredRoute(route=route, final_url=url, status_code=0, is_html=False)
                )
                continue

            if not fingerprint_checked:
                fingerprint_checked = True
                if not verify_server_fingerprint(
                    resp.text or "", dict(resp.headers), expected_fingerprint
                ):
                    raise RuntimeError(
                        f"Server fingerprint mismatch on {url}: "
                        f"expected '{expected_fingerprint}'."
                    )

            final_url = str(resp.url)
            final_path = (urlsplit(final_url).path or "/").rstrip("/") or "/"
            if _is_html_response(resp):
                dr = extract_html_ui_signals(
                    resp.text or "",
                    route=route,
                    final_url=final_url,
                    status_code=int(resp.status_code),
                )
            else:
                redirected = final_path if final_path != route else ""
                req_auth = int(resp.status_code) in (401, 403) or is_auth_path(redirected)
                dr = DiscoveredRoute(
                    route=route,
                    final_url=final_url,
                    status_code=int(resp.status_code),
                    requires_auth=req_auth,
                    redirected_to=redirected,
                    is_html=False,
                )

            discovered.append(dr)
            if dr.title and (not app_title or route == "/"):
                app_title = dr.title

            if dr.auth_form is not None:
                fkey = (
                    dr.auth_form.kind,
                    dr.auth_form.action_url,
                    dr.auth_form.username_field,
                    dr.auth_form.password_field,
                    dr.auth_form.pin_field,
                )
                if fkey not in seen_forms:
                    seen_forms.add(fkey)
                    auth_forms.append(dr.auth_form)

            for link in dr.nav_links:
                if (
                    link not in visited
                    and link not in queued
                    and "{" not in link
                    and "}" not in link
                    and is_crawlable_route(link)
                ):
                    queue.append(link)
                    queued.add(link)
    finally:
        if owns_client:
            client.close()

    return UiDiscoveryReport(
        base_url=norm_base,
        app_title=app_title,
        routes=tuple(discovered),
        discovered_auth_forms=tuple(auth_forms),
        suggested_audit_routes=select_suggested_audit_routes(discovered),
    )
