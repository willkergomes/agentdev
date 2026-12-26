"""Single-task dispatch helper routing `TaskORM` types to `PythonToolchainAdapter`."""

from __future__ import annotations

from pathlib import Path

from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import PythonToolchainAdapter, ToolchainOutcome


def execute_task(
    toolchain: PythonToolchainAdapter,
    worktree: Path,
    task: TaskORM,
    llm: LlamaServerClient,
    *,
    dry_run: bool,
    retry_feedback: str = "",
) -> tuple[ToolchainOutcome, int, str]:
    """Dispatch a single task to `PythonToolchainAdapter`, returning `(outcome, tier, strategy)`."""
    t_type = task.task_type.strip().lower()
    tier = max(0, int(task.current_tier))
    if t_type == "context":
        output_rel = task.target_path.strip() or "docs/.local_context_digest.md"
        return toolchain.run_context(worktree, output_rel, dry_run=dry_run), 0, "tier0_tool"
    if t_type == "lint-fix":
        return toolchain.run_lint_fix(worktree, task.target_path), 0, "tier0_tool"
    if t_type == "docstrings":
        allowed = (
            frozenset(s.strip() for s in task.target_symbol.split(",") if s.strip())
            if task.target_symbol
            else None
        )
        return (
            toolchain.run_docstrings(
                worktree,
                task.target_path,
                llm,
                dry_run=dry_run,
                allowed_symbols=allowed,
            ),
            max(1, tier),
            "ast_docstring",
        )
    if t_type == "coverage-tests":
        allowed = (
            frozenset(s.strip() for s in task.target_symbol.split(",") if s.strip())
            if task.target_symbol
            else None
        )
        return (
            toolchain.run_coverage_tests(
                worktree, task.target_path, llm, allowed_symbols=allowed
            ),
            max(1, tier),
            "isolated_test_file",
        )
    if t_type == "docs-draft":
        output_rel = task.target_symbol or f"docs/drafts/{Path(task.target_path).stem}.md"
        instr = retry_feedback.strip()
        return (
            toolchain.run_docs_draft(
                worktree,
                task.target_path,
                output_rel,
                llm,
                instruction=instr,
                dry_run=dry_run,
            ),
            max(1, tier),
            "docs_draft",
        )
    if t_type in ("bugfix", "refactor"):
        sym = task.target_symbol or ""
        base_instr = (
            f"Focus strictly on symbols ({sym[8:]}): apply {t_type} to {task.target_path}"
            if sym.startswith("symbols:")
            else (sym or f"Apply {t_type} to {task.target_path}")
        )
        instr = f"{base_instr}{retry_feedback}" if retry_feedback else base_instr
        return (
            toolchain.run_code_edit(worktree, task.target_path, instr, llm, dry_run=dry_run),
            max(1, tier),
            "search_replace",
        )
    return ToolchainOutcome(ok=False, detail=f"Unsupported task type: {task.task_type}"), 0, "none"
