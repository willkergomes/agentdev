# Wave 1B — Git Worktree Isolation & Draft PR Adapters

Archived 3-Block Executor Prompt for Wave 1B (`v0.1.0` Part B).

## Block 1 — Scope & Files
- **Create:** `src/agentdev/infrastructure/git/` (`__init__.py`, `worktree.py`, `pull_request.py`), `tests/unit/test_git_worktree_and_pr.py`, `.agents/prompts/wave-1b-git-worktree-and-pr.md`.
- **Edit:** `docs/SYNC_CONTEXT.md`.
- **Out of scope:** `PythonToolchainAdapter`, `llama-server` calls, `run-once` loop, Streamlit UI, and `git push`.

## Block 2 — Exact Contracts & Edge Cases
- `GitWorktreeAdapter`: isolates worktrees under `~/.agentdev/worktrees/<project>/<branch>`, reuses existing worktrees idempotently, rejects protected branches (`main`, `master`, `production`, `develop`) on worktree creation, commit, and push, and returns short commit SHA or `None` when nothing is staged.
- `GhCliPullRequestAdapter`: 3-level fallback chain (`gh pr view/create --draft` -> GitHub REST API via `AGENTDEV_GITHUB_PAT` -> Compare URL / local fallback). Never auto-merges.

## Block 3 — Verification Gate
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80` (real git repo + bare remote tests inside `tmp_path`).
- 1 atomic English Conventional Commit: `feat(git): add git worktree isolation and draft pr adapters`.
