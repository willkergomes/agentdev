"""Tier 0 QA verification on the exact PR branch with divergence guard and target extraction."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.git import GitWorktreeAdapter
from agentdev.infrastructure.toolchains import ToolchainOutcome, detect_project_venv_python

_SENSITIVE_ENV_KEYS = frozenset({
    "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "AGENTDEV_GITHUB_PAT",
    "GITHUB_TOKEN", "GROQ_API_KEY", "OPENROUTER_API_KEY", "CF_AI_GATEWAY_TOKEN",
})
_FAILED_TEST_RE = re.compile(r"FAILED\s+([A-Za-z0-9_./\\-]+\.py)::")
_FILE_LINE_RE = re.compile(r"(?:^|[\s\"'])([A-Za-z0-9_./\\-]+\.py):\d+", re.MULTILINE)
_ANY_PY_RE = re.compile(r"\b([A-Za-z0-9_./\\-]+\.py)\b")


@dataclass(frozen=True)
class QaGateEvidence:
    """Single deterministic verification gate output from `qa-verify`."""

    gate_name: str
    passed: bool
    exit_code: int
    duration_ms: int
    stdout_excerpt: str
    stderr_excerpt: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize gate evidence for storage in `handoff_payload_json`."""
        return {
            "gate_name": self.gate_name, "passed": self.passed,
            "exit_code": self.exit_code, "duration_ms": self.duration_ms,
            "stdout_excerpt": self.stdout_excerpt, "stderr_excerpt": self.stderr_excerpt,
        }


@dataclass(frozen=True)
class QaVerifyResult:
    """Complete deterministic result of running `qa-verify` on a PR branch."""

    ok: bool
    summary: str
    gates: tuple[QaGateEvidence, ...]
    failure_target_path: str
    block_human: bool = False
    diverged: bool = False

    def to_payload(self) -> dict[str, Any]:
        """Serialize result into a `handoff_payload_json`-ready dictionary."""
        return {
            "qa_passed": self.ok,
            "summary": self.summary,
            "gates": [g.to_dict() for g in self.gates],
            "failure_target_path": self.failure_target_path,
            "block_human": self.block_human,
            "diverged": self.diverged,
        }


def _sanitized_env(worktree: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SENSITIVE_ENV_KEYS}
    existing_pp = env.get("PYTHONPATH", "").strip()
    wt_str = str(worktree.resolve())
    env["PYTHONPATH"] = f"{wt_str}{os.pathsep}{existing_pp}" if existing_pp else wt_str
    return env


def _extract_failure_target_path(worktree: Path, output: str) -> str:
    """Return the first existing relative `.py` file referenced in gate output."""
    wt_resolved = worktree.resolve()
    for pattern in (_FAILED_TEST_RE, _FILE_LINE_RE, _ANY_PY_RE):
        for raw_match in pattern.findall(output):
            norm = str(raw_match).replace("\\", "/").lstrip("./")
            if not norm or norm.startswith("/") or ".." in Path(norm).parts:
                continue
            candidate = (wt_resolved / norm).resolve()
            try:
                rel = candidate.relative_to(wt_resolved).as_posix()
            except ValueError:
                continue
            if candidate.is_file():
                return rel
    return ""


def _build_gate_commands(
    worktree: Path, runtime_env_json: str, python_executable: str | None
) -> list[tuple[str, list[str]]]:
    env_cfg = ProjectRuntimeEnv.from_json(runtime_env_json)
    if env_cfg.test_cmd.strip():
        parts = shlex.split(env_cfg.test_cmd.strip())
        if parts:
            return [("test_cmd", parts)]
    py = python_executable or detect_project_venv_python(worktree) or sys.executable
    return [("ruff", [py, "-m", "ruff", "check", "."]), ("pytest", [py, "-m", "pytest", "-q"])]


def execute_qa_verify(
    worktree: Path,
    *,
    branch: str,
    runtime_env_json: str = "{}",
    python_executable: str | None = None,
    worktrees_adapter: GitWorktreeAdapter | None = None,
    fetch_remote: bool = False,
    dry_run: bool = False,
) -> tuple[ToolchainOutcome, dict[str, Any]]:
    """Verify PR branch sync/cleanliness and execute project test gates."""
    if dry_run:
        res = QaVerifyResult(True, f"Dry-run validated qa-verify on branch '{branch}'.", (), "")
        return ToolchainOutcome(ok=True, detail=res.summary), res.to_payload()

    adapter = worktrees_adapter or GitWorktreeAdapter(worktree.resolve().parent)
    sync_status = adapter.check_branch_sync(worktree, branch, fetch=fetch_remote)
    if not sync_status.clean or sync_status.diverged:
        blocked = QaVerifyResult(
            False, sync_status.detail, (), "", block_human=True, diverged=sync_status.diverged
        )
        return ToolchainOutcome(ok=False, detail=blocked.summary), blocked.to_payload()

    run_env = _sanitized_env(worktree)
    commands = _build_gate_commands(worktree, runtime_env_json, python_executable)
    gates: list[QaGateEvidence] = []
    failure_outputs: list[str] = []

    for gate_name, cmd in commands:
        t0 = time.monotonic()
        proc = subprocess.run(
            cmd, cwd=str(worktree), env=run_env, text=True,
            capture_output=True, encoding="utf-8", errors="ignore", check=False,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        passed = proc.returncode == 0
        if not passed:
            failure_outputs.append(f"{stdout}\n{stderr}")
        gates.append(QaGateEvidence(
            gate_name=gate_name, passed=passed, exit_code=proc.returncode,
            duration_ms=duration_ms, stdout_excerpt=stdout[-2000:], stderr_excerpt=stderr[-2000:],
        ))

    all_passed = all(g.passed for g in gates)
    failure_target = (
        "" if all_passed else _extract_failure_target_path(worktree, "\n".join(failure_outputs))
    )
    if all_passed:
        names = ", ".join(g.gate_name for g in gates)
        summary = f"All QA gates passed on '{branch}' ({names})."
    else:
        failed = [g.gate_name for g in gates if not g.passed]
        first_err = next(
            ((g.stderr_excerpt or g.stdout_excerpt).strip().splitlines()[-1]
             for g in gates if not g.passed and (g.stderr_excerpt or g.stdout_excerpt).strip()),
            "gate failed",
        )
        summary = f"QA gate(s) failed on '{branch}' ({', '.join(failed)}): {first_err[:300]}"

    result = QaVerifyResult(all_passed, summary, tuple(gates), failure_target)
    return ToolchainOutcome(ok=result.ok, detail=result.summary), result.to_payload()
