# Wave 4B — `SEARCH/REPLACE`, GitHub Issue Ingestion & Docker Sandbox (`v0.4.0`)

Archived 3-Block Executor Prompt for Wave 4B implementing [`specs/005-code-editing-issues-and-sandbox-spec.md`](../../specs/005-code-editing-issues-and-sandbox-spec.md).

## Block 1 — Scope & Files
- **Create:** `src/agentdev/infrastructure/toolchains/search_replace.py`, `src/agentdev/infrastructure/git/issues.py`, `src/agentdev/infrastructure/sandbox.py`, `tests/unit/test_search_replace_issues_sandbox.py`, `.agents/prompts/wave-4b-editing-issues-sandbox.md`.
- **Edit:** `src/agentdev/infrastructure/toolchains/python_toolchain.py`, `src/agentdev/infrastructure/toolchains/__init__.py`, `src/agentdev/infrastructure/git/__init__.py`, `src/agentdev/application/runner.py`, `src/agentdev/cli/main.py`, `pyproject.toml` (`0.4.0`), `src/agentdev/__init__.py` (`0.4.0`), `specs/000-architecture-and-governance.md`, `specs/005-code-editing-issues-and-sandbox-spec.md`, `README.md`, `docs/SYNC_CONTEXT.md`.

## Block 2 — Exact Contracts & Edge Cases
- `apply_search_replace()` enforces exact single-match uniqueness per block and preserves CRLF/LF.
- `GitHubIssueIngestor` runs `sanitize_for_cloud(..., external_untrusted=True)` on every issue before creating idempotent `issue-<n>` goals.
- `DockerSandboxRunner` runs with `--network none`, `--memory`, `--cpus`, and zero forwarded secrets.
- `SingleWorkerRunner` and `goal add` support `bugfix` and `refactor`.

## Block 3 — Verification Gate
- `pip install -e ".[dev]" --no-deps`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, `python -m agentdev --version` (`agentdev 0.4.0`).
- 1 atomic English Conventional Commit: `feat(editing,sandbox): add search-replace engine, github issue ingestor, docker sandbox, and release v0.4.0`.
