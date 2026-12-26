"""Command runners: sanitized local subprocess (default) and optional Docker sandbox."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

_SENSITIVE_ENV_KEYS = frozenset(
    {
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AGENTDEV_GITHUB_PAT",
        "GITHUB_TOKEN",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
    }
)

RawRunner = Callable[[Sequence[str], Path, float], subprocess.CompletedProcess[str]]


def _default_raw_runner(
    args: Sequence[str],
    cwd: Path,
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    clean_env = {k: v for k, v in os.environ.items() if k not in _SENSITIVE_ENV_KEYS}
    return subprocess.run(
        list(args),
        cwd=str(cwd),
        env=clean_env,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout_seconds,
        check=False,
    )


class SubprocessCommandRunner:
    """Default cross-platform runner stripping sensitive host environment variables."""

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float = 120.0,
    ) -> dict[str, Any]:
        """Execute `args` inside `cwd` with a sanitized environment."""
        try:
            proc = _default_raw_runner(args, cwd, timeout_seconds)
            return {
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Command timed out after {timeout_seconds:.1f}s.",
                "timed_out": True,
            }


class DockerSandboxRunner:
    """Optional hardened Docker container runner (`--network none`, zero forwarded secrets)."""

    def __init__(
        self,
        *,
        image: str = "python:3.11-slim",
        network_disabled: bool = True,
        memory_limit: str = "1g",
        cpus: str = "1.0",
        runner: RawRunner | None = None,
    ) -> None:
        self.image = image
        self.network_disabled = network_disabled
        self.memory_limit = memory_limit
        self.cpus = cpus
        self._runner = runner or _default_raw_runner

    def build_docker_command(self, args: Sequence[str], cwd: Path) -> list[str]:
        """Build the hardened `docker run` invocation mounting `cwd` at `/workspace`."""
        cmd = ["docker", "run", "--rm"]
        if self.network_disabled:
            cmd.extend(["--network", "none"])
        cmd.extend(
            [
                "--memory",
                self.memory_limit,
                "--cpus",
                self.cpus,
                "-v",
                f"{cwd.resolve()}:/workspace",
                "-w",
                "/workspace",
                self.image,
                *args,
            ]
        )
        return cmd

    def is_available(self) -> bool:
        """Return True when the local Docker daemon responds cleanly."""
        try:
            proc = self._runner(["docker", "info"], Path.cwd(), 5.0)
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float = 120.0,
    ) -> dict[str, Any]:
        """Execute `args` inside a network-isolated Docker container."""
        cmd = self.build_docker_command(args, cwd)
        try:
            proc = self._runner(cmd, cwd, timeout_seconds)
            return {
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "timed_out": False,
            }
        except subprocess.TimeoutExpired:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Docker sandbox timed out after {timeout_seconds:.1f}s.",
                "timed_out": True,
            }
        except OSError as exc:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Docker unavailable: {exc}",
                "timed_out": False,
            }
