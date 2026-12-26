"""Repository path, branch, and module-size safety policies."""

from __future__ import annotations

import re
from pathlib import Path

PROTECTED_BRANCHES: frozenset[str] = frozenset({"main", "master", "production", "develop"})
MAX_MODULE_LINES: int = 450
MAX_LOCAL_FILE_LINES: int = 400

_SEGMENT_SPLIT_RE = re.compile(r"[/\\]+")
_PRIVATE_KEY_SUFFIXES: tuple[str, ...] = (".pem", ".key")


def _resolve_repo_relative(repo_root: Path, raw_path: str) -> tuple[Path, Path]:
    """Resolve `raw_path` strictly inside `repo_root`, rejecting traversal and escapes."""
    cleaned = (raw_path or "").strip()
    if not cleaned:
        raise ValueError("Empty path is not allowed.")

    segments = [seg for seg in _SEGMENT_SPLIT_RE.split(cleaned) if seg]
    if ".." in segments:
        raise ValueError(f"Parent traversal ('..') is forbidden: {raw_path}")

    root_resolved = repo_root.resolve()
    raw_obj = Path(cleaned)
    candidate = raw_obj.resolve() if raw_obj.is_absolute() else (root_resolved / raw_obj).resolve()

    try:
        rel = candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"Path escapes repository root: {raw_path}") from exc

    if candidate == root_resolved:
        raise ValueError("Path cannot point to the repository root itself.")
    return candidate, rel


def _check_always_blocked(rel: Path, raw_path: str) -> None:
    """Reject paths containing secrets, git internals, or Cold documentation archives."""
    parts = rel.parts
    if parts and parts[0] == ".git":
        raise ValueError(f"Blocked path (.git/): {raw_path}")
    if any(part.startswith(".env") for part in parts):
        raise ValueError(f"Blocked path (.env*): {raw_path}")
    if rel.name.lower().endswith(_PRIVATE_KEY_SUFFIXES):
        raise ValueError(f"Blocked private key path: {raw_path}")
    if len(parts) >= 2 and parts[0] == "docs" and parts[1] == "vault":
        raise ValueError(f"Blocked Cold archive path (docs/vault/): {raw_path}")


class ProtectedPathPolicy:
    """Enforces safe read/write boundaries inside target repositories."""

    def validate_read(self, repo_root: Path, raw_path: str) -> Path:
        """Return resolved absolute path if reading `raw_path` is permitted."""
        candidate, rel = _resolve_repo_relative(repo_root, raw_path)
        _check_always_blocked(rel, raw_path)
        return candidate

    def validate_write(
        self,
        repo_root: Path,
        raw_path: str,
        *,
        allow_protected: bool = False,
    ) -> Path:
        """Return resolved absolute path if writing `raw_path` is permitted."""
        candidate, rel = _resolve_repo_relative(repo_root, raw_path)
        _check_always_blocked(rel, raw_path)

        if not allow_protected:
            parts = rel.parts
            if len(parts) >= 2 and parts[0] == "alembic" and parts[1] == "versions":
                raise ValueError(f"Protected migration path (alembic/versions/): {raw_path}")
            if len(parts) >= 2 and parts[0] == ".github" and parts[1] == "workflows":
                raise ValueError(f"Protected CI workflow path (.github/workflows/): {raw_path}")

        return candidate
