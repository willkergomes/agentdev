"""Runtime configuration resolution and safe UTF-8-BOM JSON loading."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentdev.domain.models import RuntimePaths


def resolve_agentdev_home(
    env: Mapping[str, str] | None = None,
    home_override: Path | None = None,
) -> RuntimePaths:
    """Resolve centralized `~/.agentdev/` layout with `AGENTDEV_HOME` or CLI override."""
    if home_override is not None:
        base = home_override.expanduser().resolve()
    else:
        source_env = os.environ if env is None else env
        raw_env = source_env.get("AGENTDEV_HOME", "").strip()
        base = Path(raw_env).expanduser().resolve() if raw_env else (Path.home() / ".agentdev")

    return RuntimePaths(
        home_dir=base,
        db_path=base / "state.db",
        logs_dir=base / "logs",
        worktrees_dir=base / "worktrees",
    )


def ensure_runtime_dirs(paths: RuntimePaths) -> RuntimePaths:
    """Create the runtime home, logs, and worktrees directories if missing."""
    paths.home_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    paths.worktrees_dir.mkdir(parents=True, exist_ok=True)
    return paths


def load_json_utf8_sig(path: Path) -> Any:
    """Read a JSON file using `utf-8-sig` to handle Windows PowerShell 5.1 BOM."""
    return json.loads(path.read_text(encoding="utf-8-sig"))
