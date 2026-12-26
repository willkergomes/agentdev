# Wave 4A — Spec 005 (`SEARCH/REPLACE`, GitHub Issues & Docker Sandbox)

Archived 3-Block Executor Prompt for Wave 4A.

## Block 1 — Scope & Files
- **Create:** `specs/005-code-editing-issues-and-sandbox-spec.md`, `.agents/prompts/wave-4a-editing-issues-sandbox-spec.md`.
- **Edit:** `specs/000-architecture-and-governance.md`, `README.md`, `docs/ROADMAP.md`, `.agents/ORCHESTRATOR_ARCHITECT.md`, `docs/SYNC_CONTEXT.md`, `tests/unit/test_config_and_cli.py`.

## Block 2 — Exact Contracts & Edge Cases
- Unique `<<<< SEARCH / ==== / >>>> REPLACE` patch engine (fail-closed uniqueness, CRLF/LF preserving).
- `GitHubIssueIngestor` with mandatory `external_untrusted=True` prompt-injection blocking and idempotent `issue-<n>` goals.
- `SubprocessCommandRunner` & optional `DockerSandboxRunner` (`--network none`, zero forwarded secrets).

## Block 3 — Verification Gate
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`.
- 1 atomic English Conventional Commit: `docs(specs): add spec 005 for search-replace editing, issue ingestion, and docker sandbox`.
