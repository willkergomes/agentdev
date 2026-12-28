"""Actor-authenticated Playwright capture, hydration wait, and route spec context."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from agentdev.domain.policies import ProtectedPathPolicy
from agentdev.domain.runtime_env import AuditManifest, AuditScenarioSpec, AuthStepSpec
from agentdev.domain.visual_audit import VisualViewportCapture

_USER_SEL = 'input[name="email"], input[name="username"], input[type="email"], input[type="text"]'
_PASS_SEL = 'input[type="password"], input[name="password"]'
_PIN_SEL = 'input[name="pin"], input[type="password"], input[inputmode="numeric"]'
_SUBMIT_SEL = 'button[type="submit"], input[type="submit"]'
_PUBLIC_ACTORS = frozenset({"", "public", "anonymous", "none"})


def resolve_auth_credentials(
    step: AuthStepSpec, *, env: Mapping[str, str] | None = None,
) -> tuple[bool, dict[str, str], str]:
    """Resolve actor credentials from env var names only without leaking secret values."""
    src, kind = (env if env is not None else os.environ), (step.kind or "").strip().lower()
    spec_map: dict[str, tuple[tuple[str, str, str], ...]] = {
        "form_login": (("username", step.username_env, "username_env"), ("password", step.password_env, "password_env")),  # noqa: E501
        "pin_entry": (("pin", step.pin_env, "pin_env"),),
        "header_token": (("token", step.token_env, "token_env"),),
    }
    if kind not in spec_map:
        return False, {}, f"Unsupported auth kind: {step.kind or '(empty)'}"
    creds, missing = {}, []
    for out_key, var_name, label in spec_map[kind]:
        if not (clean := var_name.strip()):
            missing.append(label)
        elif not (val := str(src.get(clean, "")).strip()):
            missing.append(clean)
        else:
            creds[out_key] = val
    return (True, creds, "") if not missing else (False, {}, f"Missing auth env vars: {', '.join(missing)}")  # noqa: E501


def _act(page: Any, selector: str, value: str | None = None) -> None:
    if hasattr(page, "locator"):
        loc = page.locator(selector).first
        loc.fill(value) if value is not None else loc.click()
    else:
        page.fill(selector, value) if value is not None else page.click(selector)


def perform_playwright_actor_auth(
    page: Any, base_url: str, step: AuthStepSpec, *, env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Authenticate a Playwright page/context using env-var-referenced credentials."""
    ok, creds, err = resolve_auth_credentials(step, env=env)
    if not ok:
        return False, err
    kind = (step.kind or "").strip().lower()
    target = urljoin(base_url.rstrip("/") + "/", step.url.lstrip("/")) if step.url.strip() else base_url  # noqa: E501
    try:
        if kind == "header_token":
            hdrs = {step.header_name.strip() or "Authorization": f"Bearer {creds['token']}"}
            setter = page.set_extra_http_headers if hasattr(page, "set_extra_http_headers") else page.context.set_extra_http_headers  # noqa: E501
            setter(hdrs)
            return True, f"Authenticated via {kind}"
        page.goto(target, wait_until="load", timeout=30_000)
        if kind == "form_login":
            _act(page, _USER_SEL, creds["username"])
            _act(page, _PASS_SEL, creds["password"])
        else:
            _act(page, _PIN_SEL, creds["pin"])
        _act(page, _SUBMIT_SEL)
        if hasattr(page, "wait_for_load_state"):
            with contextlib.suppress(Exception):
                page.wait_for_load_state("load", timeout=10_000)
        return True, f"Authenticated via {kind}"
    except Exception as exc:
        return False, f"Actor auth ({kind}) failed: {type(exc).__name__}"


def wait_for_hydration(page: Any, selector: str = "", *, timeout_ms: int = 5_000) -> None:
    """Wait for an explicit hydration selector or fallback `body` visibility cleanly."""
    target = selector.strip() or "body"
    with contextlib.suppress(Exception):
        if hasattr(page, "locator"):
            page.locator(target).first.wait_for(state="visible", timeout=timeout_ms)
        elif hasattr(page, "wait_for_selector"):
            page.wait_for_selector(target, state="visible", timeout=timeout_ms)


def _read_safe_excerpt(
    worktree: Path, raw_rel: str, policy: ProtectedPathPolicy, *, limit: int = 450,
) -> str:
    rel = (raw_rel or "").strip()
    norm = rel.replace("\\", "/").lower()
    if not rel or "docs/vault" in norm or any(p.startswith(".env") for p in norm.split("/")):
        return ""
    try:
        path = policy.validate_read(worktree, rel)
        return path.read_text(encoding="utf-8-sig", errors="ignore").strip()[:limit] if path.is_file() else ""  # noqa: E501
    except (OSError, ValueError):
        return ""


def build_route_spec_context(
    worktree: Path, manifest: AuditManifest | None,
    *, playbook_paths: Sequence[str] = (), max_chars: int = 1_800,
) -> str:
    """Build bounded VLM prompt context from scenario expectations, `spec_ref`, and playbooks."""
    if max_chars <= 0:
        return ""
    policy, blocks, seen_refs = ProtectedPathPolicy(), [], set()
    for sc in (manifest.scenarios if manifest is not None else ()):
        expect = f" | expect: {sc.expected_text}" if sc.expected_text else ""
        blocks.append(f"- Route {sc.route} (actor={sc.actor}): {sc.name}{expect}")
        if sc.spec_ref and sc.spec_ref not in seen_refs:
            seen_refs.add(sc.spec_ref)
            if excerpt := _read_safe_excerpt(worktree, sc.spec_ref, policy):
                blocks.append(f"[spec: {sc.spec_ref}]\n{excerpt}")
    for pb in playbook_paths:
        if pb and pb not in seen_refs:
            seen_refs.add(pb)
            if excerpt := _read_safe_excerpt(worktree, pb, policy):
                blocks.append(f"[playbook: {pb}]\n{excerpt}")
    return "\n".join(blocks).strip()[:max_chars]


def _match_actor_step(manifest: AuditManifest | None, actor: str) -> AuthStepSpec | None:
    if manifest is None or not manifest.actors or actor.strip().lower() in _PUBLIC_ACTORS:
        return None
    needle = actor.strip().lower()
    for step in manifest.actors:
        if str(getattr(step, "name", "")).strip().lower() == needle or step.kind.strip().lower() == needle:  # noqa: E501
            return step
    return manifest.actors[0]


def _capture_page(
    context: Any, base_url: str, sc: AuditScenarioSpec, vp: tuple[int, int],
    safe_actor: str, artifacts_dir: Path,
) -> VisualViewportCapture:
    page = context.new_page()
    page.set_viewport_size({"width": vp[0], "height": vp[1]})
    errs: tuple[list[str], list[str], list[str]] = ([], [], [])
    c_errs, p_errs, f_reqs = errs
    page.on("console", lambda m: c_errs.append(str(getattr(m, "text", ""))) if getattr(m, "type", "") == "error" else None)  # noqa: E501
    page.on("pageerror", lambda e: p_errs.append(str(e)))
    page.on("requestfailed", lambda r: f_reqs.append(f"{getattr(r, 'method', 'GET')} {getattr(r, 'url', '')}"))  # noqa: E501
    resp = page.goto(urljoin(base_url.rstrip("/") + "/", sc.route.lstrip("/")), wait_until="networkidle", timeout=30_000)  # noqa: E501
    wait_for_hydration(page, sc.wait_for_selector)
    shot = artifacts_dir / f"{safe_actor}_{sc.route.strip('/').replace('/', '_') or 'root'}_{vp[0]}x{vp[1]}.png"  # noqa: E501
    page.screenshot(path=str(shot), full_page=True)
    page.close()
    return VisualViewportCapture(
        sc.route, vp, shot, resp.status if resp is not None else 200,
        tuple(c_errs), tuple(p_errs), tuple(f_reqs),
    )


def authenticated_playwright_capture(
    base_url: str, routes: tuple[str, ...], viewports: tuple[tuple[int, int], ...],
    artifacts_dir: Path, *, manifest: AuditManifest | None = None,
    env: Mapping[str, str] | None = None,
) -> list[VisualViewportCapture]:
    """Capture authenticated per-actor screenshots with hydration waits via lazy Playwright."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ImportError('Playwright is not installed. Run: pip install -e ".[visual]" and `playwright install chromium`.') from exc  # noqa: E501
    scenarios = manifest.scenarios if manifest and manifest.scenarios else tuple(AuditScenarioSpec(name=r, route=r, actor="public") for r in routes)  # noqa: E501
    grouped: dict[str, list[AuditScenarioSpec]] = {}
    for sc in scenarios:
        grouped.setdefault((sc.actor or "public").strip() or "public", []).append(sc)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    captures: list[VisualViewportCapture] = []
    with sync_playwright() as pw, contextlib.closing(pw.chromium.launch(headless=True)) as browser:
        for actor_name, actor_scenarios in grouped.items():
            with contextlib.closing(browser.new_context()) as context:
                if (step := _match_actor_step(manifest, actor_name)) is not None:
                    with contextlib.closing(context.new_page()) as auth_page:
                        ok, err = perform_playwright_actor_auth(auth_page, base_url, step, env=env)
                    if not ok:
                        raise RuntimeError(err)
                safe_actor = actor_name.lower().replace("/", "_")
                captures.extend(_capture_page(context, base_url, sc, vp, safe_actor, artifacts_dir) for sc in actor_scenarios for vp in viewports)  # noqa: E501
    return captures
