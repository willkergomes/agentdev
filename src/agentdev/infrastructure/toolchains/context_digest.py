"""Deterministic Tier 0 repository context digest builder."""

from __future__ import annotations

import subprocess
from pathlib import Path

from agentdev.domain.policies import ProtectedPathPolicy

from .ast_guard import build_python_repo_map


def execute_context_digest(
    *,
    worktree: Path,
    output_rel: str,
    path_policy: ProtectedPathPolicy,
    scope: str = "src",
    dry_run: bool = False,
) -> tuple[bool, str, tuple[Path, ...]]:
    """Generate a compact Markdown digest combining git log, tests list, and AST repo map."""
    try:
        out_path = path_policy.validate_write(worktree, output_rel)
    except ValueError as exc:
        return False, str(exc), ()

    wt_resolved = worktree.resolve()
    git_res = subprocess.run(
        ["git", "log", "--oneline", "-n", "10"],
        cwd=str(wt_resolved),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    git_log = git_res.stdout.strip() if git_res.returncode == 0 else "(git log unavailable)"

    tests_dir = wt_resolved / "tests"
    test_files = (
        sorted(p.relative_to(wt_resolved).as_posix() for p in tests_dir.rglob("test_*.py"))
        if tests_dir.is_dir()
        else []
    )
    repo_map = build_python_repo_map(wt_resolved, scope=scope)

    sections = [
        "# Repository Context Digest",
        "",
        "Generated deterministically by `agentdev` (`context`, Tier 0).",
        "",
        "## Recent Commits",
        "```text",
        git_log,
        "```",
        "",
        "## Test Suite",
        *(f"- `{tf}`" for tf in test_files),
        "",
        repo_map.rstrip(),
    ]
    digest = "\n".join(sections).rstrip() + "\n"

    if dry_run:
        return True, f"Dry-run validated context digest ({len(digest)} chars).", ()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(digest, encoding="utf-8", newline="\n")
    return True, f"Wrote context digest to {output_rel}.", (out_path,)
