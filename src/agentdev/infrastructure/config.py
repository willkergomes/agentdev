"""Runtime configuration resolution and safe UTF-8-BOM JSON loading."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from agentdev.domain.models import RuntimePaths


def _apply_dotenv_file(
    dotenv_path: Path,
    target_env: MutableMapping[str, str],
    *,
    override: bool,
) -> None:
    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export") and len(line) > 6 and line[6].isspace():
            line = line[6:].lstrip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key or key.startswith("#"):
            continue
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if override or key not in target_env:
            target_env[key] = val


def load_dotenv_if_present(
    search_dirs: Sequence[Path] | None = None,
    *,
    override: bool = False,
    env: MutableMapping[str, str] | None = None,
) -> list[Path]:
    """Load `.env` files from `cwd` and `AGENTDEV_HOME` without logging secret values."""
    target_env: MutableMapping[str, str] = os.environ if env is None else env
    if search_dirs is None and env is None and "PYTEST_CURRENT_TEST" in os.environ:
        return []
    if target_env.get("AGENTDEV_NO_DOTENV", "").strip().lower() in ("1", "true", "yes", "on"):
        return []

    raw_dirs = (
        [Path.cwd(), resolve_agentdev_home(env=target_env).home_dir]
        if search_dirs is None
        else list(search_dirs)
    )
    seen_dirs: set[Path] = set()
    loaded: list[Path] = []
    for raw_dir in raw_dirs:
        resolved_dir = raw_dir.expanduser().resolve()
        if resolved_dir in seen_dirs:
            continue
        seen_dirs.add(resolved_dir)
        dotenv_path = resolved_dir / ".env"
        if not dotenv_path.is_file():
            continue
        _apply_dotenv_file(dotenv_path, target_env, override=override)
        loaded.append(dotenv_path)
    return loaded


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
