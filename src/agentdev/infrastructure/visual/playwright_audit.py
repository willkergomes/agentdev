"""Playwright + Vision visual audit adapter with ephemeral server management and offline mocks."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

from agentdev.domain.policies import ProtectedPathPolicy
from agentdev.domain.runtime_env import AuditManifest, verify_server_fingerprint
from agentdev.domain.visual_audit import (
    ProjectRuntimeEnv,
    VisualAuditReport,
    VisualViewportCapture,
    evaluate_deterministic_capture_gate,
    parse_visual_audit_json,
    render_visual_audit_markdown,
)
from agentdev.infrastructure.llm import (
    LlmInvocationResult,
    VisionInvocationResult,
    invoke_vision_chat,
)
from agentdev.infrastructure.toolchains import ToolchainOutcome, detect_project_venv_python

from .actor_auth import authenticated_playwright_capture, build_route_spec_context

CaptureFn = Callable[
    [str, tuple[str, ...], tuple[tuple[int, int], ...], Path],
    Sequence[VisualViewportCapture],
]
VisionFn = Callable[..., VisionInvocationResult]
PopenFn = Callable[..., Any]
HealthFn = Callable[[str], bool]
FingerprintFn = Callable[[str], tuple[str, dict[str, str]]]

_SYSTEM_VISION_PROMPT = (
    "You are a senior QA & UI/UX engineer auditing live web screenshots. "
    "Inspect layout, overflow, clipped labels, contrast, and broken UI states. "
    'Respond ONLY with JSON: {"defects": [{"severity": "CRITICAL|MINOR|OK", '
    '"title": "...", "detail": "...", "route": "/", "viewport": "1280x720", '
    '"selector": ""}], "verified_ok": ["..."]}.'
)


@dataclass(frozen=True)
class VisualAuditReadiness:
    """Preflight readiness summary for running `ui-audit`."""

    ready: bool
    checks: tuple[tuple[str, bool, str], ...]
    summary: str


def check_visual_audit_readiness(
    runtime_env: ProjectRuntimeEnv,
    *,
    has_vision_profile: bool = True,
) -> VisualAuditReadiness:
    """Check Playwright package, target `health_url`, dev command, and vision profile."""
    pw_ok = importlib.util.find_spec("playwright") is not None
    health_url = runtime_env.health_url.strip()
    health_ok = bool(health_url)
    dev_cmd = runtime_env.dev_server_cmd.strip()
    checks: tuple[tuple[str, bool, str], ...] = (
        (
            "playwright",
            pw_ok,
            "installed" if pw_ok else 'missing (pip install -e ".[visual]")',
        ),
        (
            "health_url",
            health_ok,
            health_url if health_ok else "missing (`agentdev project set-env --health-url ...`)",
        ),
        (
            "dev_server_cmd",
            True,
            dev_cmd if dev_cmd else "unset (assumes external running server)",
        ),
        (
            "vision_profile",
            has_vision_profile,
            "configured" if has_vision_profile else "no enabled vision-capable LLM profile",
        ),
    )
    ready = pw_ok and health_ok and has_vision_profile
    failing = [name for name, ok, _ in checks if not ok]
    summary = "all required checks passed" if ready else f"missing: {', '.join(failing)}"
    return VisualAuditReadiness(ready=ready, checks=checks, summary=summary)


def default_playwright_capture(
    base_url: str,
    routes: tuple[str, ...],
    viewports: tuple[tuple[int, int], ...],
    artifacts_dir: Path,
) -> list[VisualViewportCapture]:
    """Capture desktop/mobile screenshots and JS/network errors using lazy Playwright."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ImportError(
            'Playwright is not installed. Run: pip install -e ".[visual]" '
            "and `playwright install chromium`."
        ) from exc

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    captures: list[VisualViewportCapture] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for route in routes:
                target_url = urljoin(base_url.rstrip("/") + "/", route.lstrip("/"))
                for width, height in viewports:
                    page = browser.new_page(viewport={"width": width, "height": height})
                    c_errs: list[str] = []
                    p_errs: list[str] = []
                    f_reqs: list[str] = []

                    def _on_console(msg: Any, buf: list[str] = c_errs) -> None:
                        if getattr(msg, "type", "") == "error":
                            buf.append(str(getattr(msg, "text", "")))

                    def _on_pageerr(err: Any, buf: list[str] = p_errs) -> None:
                        buf.append(str(err))

                    def _on_reqfail(req: Any, buf: list[str] = f_reqs) -> None:
                        buf.append(f"{getattr(req, 'method', 'GET')} {getattr(req, 'url', '')}")

                    page.on("console", _on_console)
                    page.on("pageerror", _on_pageerr)
                    page.on("requestfailed", _on_reqfail)
                    resp = page.goto(target_url, wait_until="networkidle", timeout=30_000)
                    safe_route = route.strip("/").replace("/", "_") or "root"
                    shot_path = artifacts_dir / f"{safe_route}_{width}x{height}.png"
                    page.screenshot(path=str(shot_path), full_page=True)
                    page.close()
                    captures.append(
                        VisualViewportCapture(
                            route, (width, height), shot_path,
                            resp.status if resp is not None else 200,
                            tuple(c_errs), tuple(p_errs), tuple(f_reqs),
                        )
                    )
        finally:
            browser.close()
    return captures


def _default_health_check(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2.0, follow_redirects=True).status_code < 500
    except Exception:
        return False


def _default_fingerprint_fetch(url: str) -> tuple[str, dict[str, str]]:
    resp = httpx.get(url, timeout=5.0, follow_redirects=True)
    return resp.text, dict(resp.headers)


def _stop_process(proc: Any) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            pid = getattr(proc, "pid", None)
            if isinstance(pid, int) and pid > 0:
                try:
                    res = subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if res.returncode == 0:
                        return
                except Exception:
                    pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    except Exception:
        pass


def _resolve_llm_endpoint(llm: Any) -> tuple[str, str, str | None, Any, dict[str, str]]:
    base_url = str(getattr(llm, "base_url", "http://127.0.0.1:8080/v1"))
    model = str(getattr(llm, "model", "local-model"))
    api_key = getattr(llm, "_api_key", None)
    http_client = getattr(llm, "_http_client", None)
    if base_url.startswith("gateway://") and getattr(llm, "_vision_base_url", None):
        raw_headers = getattr(llm, "_vision_extra_headers", None) or {}
        return (
            str(llm._vision_base_url),
            model,
            getattr(llm, "_vision_api_key", None),
            http_client,
            dict(raw_headers),
        )
    return base_url, model, api_key, http_client, {}


def _write_report(report_path: Path, report: VisualAuditReport) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_visual_audit_markdown(report), encoding="utf-8", newline="\n")


def _write_defects_json(artifacts_dir: Path, report: VisualAuditReport) -> None:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "target_url": report.target_url,
        "passed": report.passed,
        "defects": [
            {
                "severity": d.severity, "title": d.title, "detail": d.detail,
                "route": d.route, "viewport": d.viewport, "selector": d.selector,
            }
            for d in report.defects
        ],
    }
    (artifacts_dir / "defects.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
    )


class PlaywrightVisualAuditAdapter:
    """Executes `ui-audit` tasks with deterministic runtime gates + VLM visual inspection."""

    def __init__(
        self,
        *,
        capture_fn: CaptureFn | None = None,
        vision_fn: VisionFn | None = None,
        popen_fn: PopenFn | None = None,
        health_fn: HealthFn | None = None,
        fingerprint_fn: FingerprintFn | None = None,
        path_policy: ProtectedPathPolicy | None = None,
        server_boot_timeout_seconds: float = 15.0,
    ) -> None:
        self._capture_fn = capture_fn or default_playwright_capture
        self._custom_capture_fn = capture_fn is not None
        self._vision_fn = vision_fn or invoke_vision_chat
        self._popen_fn = popen_fn or subprocess.Popen
        self._health_fn = health_fn or _default_health_check
        self._fingerprint_fn = fingerprint_fn or _default_fingerprint_fetch
        self._policy = path_policy or ProtectedPathPolicy()
        self._boot_timeout = max(0.5, server_boot_timeout_seconds)

    def _boot_dev_server(
        self, worktree: Path, runtime_env: ProjectRuntimeEnv, target_url: str
    ) -> tuple[Any, str | None]:
        cmd_parts = shlex.split(runtime_env.dev_server_cmd.strip())
        if not cmd_parts:
            return None, None
        if cmd_parts[0].lower() in ("python", "python.exe"):
            venv_py = detect_project_venv_python(worktree)
            if venv_py:
                cmd_parts[0] = venv_py
        proc = self._popen_fn(
            cmd_parts, cwd=str(worktree), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        deadline = time.monotonic() + self._boot_timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return proc, f"Dev server exited prematurely (code={proc.returncode})."
            if self._health_fn(target_url):
                return proc, None
            time.sleep(0.2)
        return proc, f"Dev server failed health check at {target_url} within {self._boot_timeout}s."

    def run_audit(
        self, worktree: Path, *, runtime_env: ProjectRuntimeEnv, artifacts_dir: Path,
        llm: Any, output_rel: str = "docs/audits/ui-audit.md", instruction: str = "",
        rules_context: str = "", dry_run: bool = False,
        audit_manifest: AuditManifest | None = None,
        playbook_paths: Sequence[str] = (),
    ) -> ToolchainOutcome:
        """Run Playwright capture, Tier 0 fail-fast, VLM inspection, and write report."""
        try:
            report_path = self._policy.validate_write(worktree, output_rel)
        except ValueError as exc:
            return ToolchainOutcome(ok=False, detail=str(exc))

        target_url = runtime_env.health_url.strip()
        if not target_url:
            return ToolchainOutcome(
                ok=False,
                detail=(
                    "ui-audit blocked: missing health_url in ProjectRuntimeEnv "
                    "(refusing to fall back to port 8501). Run env-discover/env-up "
                    "or configure `agentdev project set-env --health-url ...`."
                ),
            )
        routes, viewports = runtime_env.audit_routes, runtime_env.viewports
        if dry_run:
            msg = f"Dry-run validated ui-audit for {target_url} ({len(routes)}x{len(viewports)})."
            return ToolchainOutcome(ok=True, detail=msg)

        artifacts_dir.mkdir(parents=True, exist_ok=True)
        proc: Any = None
        try:
            if runtime_env.dev_server_cmd.strip():
                proc, boot_err = self._boot_dev_server(worktree, runtime_env, target_url)
                if boot_err:
                    return ToolchainOutcome(ok=False, detail=boot_err)
            expected_fp = runtime_env.expected_fingerprint.strip()
            if expected_fp:
                try:
                    fp_body, fp_headers = self._fingerprint_fn(target_url)
                except Exception as exc:
                    return ToolchainOutcome(
                        ok=False,
                        detail=f"Server fingerprint check failed at {target_url}: {exc}",
                    )
                if not verify_server_fingerprint(fp_body, fp_headers, expected_fp):
                    return ToolchainOutcome(
                        ok=False,
                        detail=(
                            f"Server fingerprint mismatch at {target_url}: "
                            f"expected '{expected_fp}' (wrong app running?)."
                        ),
                    )
            try:
                if (
                    not self._custom_capture_fn
                    and audit_manifest is not None
                    and audit_manifest.scenarios
                ):
                    captures = tuple(
                        authenticated_playwright_capture(
                            target_url, routes, viewports, artifacts_dir, manifest=audit_manifest
                        )
                    )
                else:
                    captures = tuple(
                        self._capture_fn(target_url, routes, viewports, artifacts_dir)
                    )
            except ImportError as exc:
                return ToolchainOutcome(ok=False, detail=str(exc))
            except Exception as exc:
                return ToolchainOutcome(ok=False, detail=f"Playwright capture failed: {exc}")
            if not captures:
                return ToolchainOutcome(ok=False, detail="No viewport screenshots captured.")

            det_defects = evaluate_deterministic_capture_gate(captures)
            if any(d.severity == "CRITICAL" for d in det_defects):
                report = VisualAuditReport(
                    target_url, captures, tuple(det_defects),
                    "Failed Tier 0 deterministic runtime gate (JS error or HTTP 5xx).",
                    report_path, False,
                )
                _write_report(report_path, report)
                _write_defects_json(artifacts_dir, report)
                return ToolchainOutcome(
                    ok=False,
                    detail=f"Tier 0 visual gate critical failure ({len(det_defects)} finding(s)).",
                    changed_paths=(report_path,),
                )

            vp_desc = ", ".join(f"{c.route}@{c.viewport[0]}x{c.viewport[1]}" for c in captures)
            rules_block = (
                f"\n\nProject Rules & Skill Context:\n{rules_context.strip()}"
                if rules_context.strip()
                else ""
            )
            spec_ctx = build_route_spec_context(
                worktree, audit_manifest, playbook_paths=playbook_paths
            )
            spec_block = f"\n\nRoute & Spec Context:\n{spec_ctx}" if spec_ctx else ""
            user_prompt = (
                f"Audit screenshots for {target_url} ({vp_desc}).\n"
                f"{instruction}{rules_block}{spec_block}"
            ).strip()
            image_paths = [c.screenshot_path for c in captures]
            chat_vision_fn = getattr(llm, "chat_vision", None)
            if self._vision_fn is invoke_vision_chat and callable(chat_vision_fn):
                vres: VisionInvocationResult = chat_vision_fn(
                    _SYSTEM_VISION_PROMPT, user_prompt, image_paths
                )
            else:
                base_url, model, api_key, http_client, extra_headers = _resolve_llm_endpoint(llm)
                vision_kwargs: dict[str, Any] = {}
                if extra_headers:
                    vision_kwargs["extra_headers"] = extra_headers
                vres = self._vision_fn(
                    base_url=base_url, model=model, system_prompt=_SYSTEM_VISION_PROMPT,
                    user_prompt=user_prompt, image_paths=image_paths,
                    api_key=api_key, http_client=http_client, **vision_kwargs,
                )
            llm_res = LlmInvocationResult(
                ok=vres.ok, text=vres.text, model=vres.model, input_tokens=vres.input_tokens,
                output_tokens=vres.output_tokens, latency_ms=vres.latency_ms, error=vres.error,
            )
            if not vres.ok:
                return ToolchainOutcome(
                    ok=False, detail=vres.error or "Vision call failed.", llm_results=(llm_res,)
                )
            try:
                vlm_defects = parse_visual_audit_json(vres.text)
            except ValueError as exc:
                return ToolchainOutcome(ok=False, detail=str(exc), llm_results=(llm_res,))

            all_defects = tuple([*det_defects, *vlm_defects])
            passed = not any(d.severity == "CRITICAL" for d in all_defects)
            report = VisualAuditReport(
                target_url, captures, all_defects,
                f"Audited {len(captures)} viewport(s) with {vres.model}.", report_path, passed,
            )
            _write_report(report_path, report)
            _write_defects_json(artifacts_dir, report)
            status = "PASS" if passed else "CRITICAL DEFECTS"
            msg = f"Visual audit {status}: wrote {output_rel} ({len(all_defects)} finding(s))."
            return ToolchainOutcome(
                ok=passed, detail=msg, changed_paths=(report_path,), llm_results=(llm_res,),
            )
        finally:
            _stop_process(proc)
