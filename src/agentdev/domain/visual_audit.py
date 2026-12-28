"""Pure domain contracts and deterministic gates for `ui-audit` (Playwright + Vision)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_AUDIT_ROUTES: tuple[str, ...] = ("/",)
DEFAULT_AUDIT_VIEWPORTS: tuple[tuple[int, int], ...] = ((1280, 720), (390, 844))

@dataclass(frozen=True)
class ProjectRuntimeEnv:
    """Per-project runtime, dev-server, and UI audit settings stored as JSON."""
    command_runner: str = "local"
    docker_image: str = ""
    dev_server_cmd: str = ""
    health_url: str = ""
    test_cmd: str = ""
    audit_routes: tuple[str, ...] = DEFAULT_AUDIT_ROUTES
    viewports: tuple[tuple[int, int], ...] = DEFAULT_AUDIT_VIEWPORTS
    branch_pattern: str = ""
    expected_fingerprint: str = ""
    audit_manifest_path: str = ""

    def __post_init__(self) -> None:
        runner = self.command_runner.strip().lower()
        if runner not in ("local", "docker"):
            raise ValueError(f"Unsupported command_runner '{self.command_runner}'.")
        object.__setattr__(self, "command_runner", runner)

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-compatible dictionary."""
        return {
            "command_runner": self.command_runner, "docker_image": self.docker_image,
            "dev_server_cmd": self.dev_server_cmd, "health_url": self.health_url,
            "test_cmd": self.test_cmd, "audit_routes": list(self.audit_routes),
            "viewports": [[w, h] for w, h in self.viewports],
            "branch_pattern": self.branch_pattern,
            "expected_fingerprint": self.expected_fingerprint,
            "audit_manifest_path": self.audit_manifest_path,
        }

    def to_json(self) -> str:
        """Serialize into deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> ProjectRuntimeEnv:
        """Deserialize from a mapping, falling back cleanly to safe defaults."""
        if not data:
            return cls()
        r = data.get("audit_routes")
        routes = tuple(str(x).strip() for x in (
            () if r is None else (r.split(",") if isinstance(r, str) else r)
        ) if str(x).strip()) or DEFAULT_AUDIT_ROUTES
        vps = tuple((int(e[0]), int(e[1])) for e in (data.get("viewports") or ())
                    if isinstance(e, (list, tuple)) and len(e) == 2
                    and int(e[0]) > 0 and int(e[1]) > 0) or DEFAULT_AUDIT_VIEWPORTS
        def _s(k: str) -> str:
            return str(data.get(k) or "").strip()
        return cls(str(data.get("command_runner") or "local"), _s("docker_image"),
                   _s("dev_server_cmd"), _s("health_url"), _s("test_cmd"), routes, vps,
                   _s("branch_pattern"), _s("expected_fingerprint"), _s("audit_manifest_path"))

    @classmethod
    def from_json(cls, raw: str | None) -> ProjectRuntimeEnv:
        """Deserialize from JSON string (tolerating empty or invalid payloads)."""
        text = (raw or "").strip()
        try:
            loaded = json.loads(text) if text else None
        except json.JSONDecodeError:
            loaded = None
        return cls.from_dict(loaded if isinstance(loaded, Mapping) else None)


@dataclass(frozen=True)
class VisualViewportCapture:
    """Single viewport capture and runtime telemetry gathered during `ui-audit`."""
    route: str
    viewport: tuple[int, int]
    screenshot_path: Path
    status_code: int = 200
    console_errors: tuple[str, ...] = ()
    page_errors: tuple[str, ...] = ()
    failed_requests: tuple[str, ...] = ()


@dataclass(frozen=True)
class VisualAuditDefect:
    """Single visual or runtime finding (`CRITICAL`, `MINOR`, or `OK`)."""
    severity: str
    title: str
    detail: str
    route: str = "/"
    viewport: str = ""
    selector: str = ""


@dataclass(frozen=True)
class VisualAuditReport:
    """Complete `ui-audit` report rendered to Markdown inside the goal worktree."""
    target_url: str
    captures: tuple[VisualViewportCapture, ...]
    defects: tuple[VisualAuditDefect, ...]
    summary: str = ""
    report_path: Path | None = None
    passed: bool = True


def evaluate_deterministic_capture_gate(
    captures: Sequence[VisualViewportCapture],
) -> list[VisualAuditDefect]:
    """Tier 0 deterministic gate: flags JS `page_errors` & HTTP `5xx` as `CRITICAL`."""
    out: list[VisualAuditDefect] = []
    for c in captures:
        vp = f"{c.viewport[0]}x{c.viewport[1]}"
        if c.status_code >= 500 or c.status_code == 0:
            msg = f"Route {c.route} returned HTTP {c.status_code} at {vp}."
            out.append(VisualAuditDefect("CRITICAL", f"HTTP {c.status_code}", msg, c.route, vp))
        out.extend(VisualAuditDefect("CRITICAL", "JS pageerror", e.strip()[:400], c.route, vp)
                   for e in c.page_errors)
        out.extend(VisualAuditDefect("MINOR", "Failed request", r.strip()[:400], c.route, vp)
                   for r in c.failed_requests)
    return out

def _to_def(item: Any, d_sev: str = "MINOR") -> VisualAuditDefect | None:
    if isinstance(item, str) and item.strip():
        return VisualAuditDefect(d_sev, item.strip()[:120], item.strip())
    if not isinstance(item, Mapping):
        return None
    raw_s = str(item.get("severity") or d_sev).strip().upper()
    sev = ("CRITICAL" if raw_s in ("CRITICAL", "HIGH", "ERROR", "BLOCKER", "FAIL")
           else "OK" if raw_s in ("OK", "PASS", "PASSED", "VERIFIED", "VERIFIED OK") else "MINOR")
    ttl = str(item.get("title") or item.get("issue") or "Visual check").strip()
    dtl = str(item.get("detail") or item.get("description") or ttl).strip()
    return VisualAuditDefect(sev, ttl[:160], dtl[:500], str(item.get("route") or "/").strip(),
                             str(item.get("viewport") or "").strip(),
                             str(item.get("selector") or "").strip())


def parse_visual_audit_json(raw_text: str) -> list[VisualAuditDefect]:
    """Parse VLM visual inspection JSON into normalized `VisualAuditDefect` items."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    body = fence.group(1).strip() if fence else cleaned
    data = json.loads(body) if body else None
    if data is None:
        raise ValueError("Empty visual audit JSON payload.")
    if isinstance(data, list):
        return [d for e in data if (d := _to_def(e)) is not None]
    if not isinstance(data, Mapping):
        raise ValueError("Expected JSON object or array for visual audit defects.")
    bks = (("defects", "MINOR"), ("critical", "CRITICAL"), ("minor", "MINOR"),
           ("verified_ok", "OK"))
    return [d for k, s in bks if isinstance(data.get(k), list)
            for e in data[k] if (d := _to_def(e, s)) is not None]


def render_visual_audit_markdown(report: VisualAuditReport) -> str:
    """Render a `VisualAuditReport` grouped into `Critical`, `Minor`, and `Verified OK`."""
    lines = [f"# UI Visual Audit Report ({'PASS' if report.passed else 'FAIL'})", "",
             f"- **Target URL:** `{report.target_url}`", f"- **Viewports:** {len(report.captures)}",
             *(([f"- **Summary:** {report.summary}"]) if report.summary else []), ""]
    for heading, sev in (("Critical", "CRITICAL"), ("Minor", "MINOR"), ("Verified OK", "OK")):
        matched = [d for d in report.defects if d.severity == sev]
        lines.extend([f"## {heading}", *(["- _(none)_"] if not matched else [])])
        for d in matched:
            loc = " · ".join(p for p in (d.route, d.viewport, d.selector) if p)
            lines.append(f"- **{d.title}**{f' (`{loc}`)' if loc else ''}: {d.detail}")
        lines.append("")
    return "\n".join(lines)
