# Wave 2A — Spec-Driven Development Foundation (`specs/000`–`003`)

Archived 3-Block Executor Prompt for Wave 2A.

## Block 1 — Scope & Files
- **Create:** `specs/000-architecture-and-governance.md`, `specs/001-persistence-and-worktree-spec.md`, `specs/002-python-toolchain-and-runner-spec.md`, `specs/003-escalation-safety-and-breaker-spec.md`, `.agents/prompts/wave-2a-specs-foundation.md`.
- **Edit:** `README.md`, `AGENTS.md`, `.agents/ORCHESTRATOR_ARCHITECT.md`, `docs/ROADMAP.md`, `docs/SYNC_CONTEXT.md`, `tests/unit/test_config_and_cli.py`.
- **Out of scope:** Runtime code changes, `agentkit` vendoring (Wave 2B), and `git push`.

## Block 2 — Exact Contracts & Edge Cases
- Specs `000`–`002` accurately document the locked `v0.1.0` contracts.
- Spec `003` defines the executable forward contract for Wave 2B (`agentkit` selective vendoring, per-tier `BudgetRouter`, code-aware `InputGuard` + `CodeAndEnvRedactor`, pure `domain/escalation.py`, AST auto-split, FinOps baseline telemetry).
- Guardrail test `test_version_consistency_and_specs_governance()` validates `pyproject.toml` version == `agentdev.__version__` and presence/non-emptiness of required governance and spec files.

## Block 3 — Verification Gate
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`.
- 1 atomic English Conventional Commit: `docs(specs): add executable specs 000-003 and governance guardrail tests`.
