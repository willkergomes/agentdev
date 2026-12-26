# Wave 2B — `agentkit` Tiered Gateway, Cloud Safety Gate, AST Auto-Split & Smart Breaker (`v0.2.0`)

Archived 3-Block Executor Prompt for Wave 2B implementing [`specs/003-escalation-safety-and-breaker-spec.md`](../../specs/003-escalation-safety-and-breaker-spec.md).

## Block 1 — Scope & Files
- **Vendor:** `src/agentdev/_vendor/agentkit/` (`budget`, `safety`, `structured` + `VENDOR_MANIFEST.json`) via `agentkit/tools/vendor.py`.
- **Create:** `src/agentdev/_vendor/__init__.py`, `src/agentdev/domain/escalation.py`, `src/agentdev/infrastructure/llm/safety.py`, `src/agentdev/infrastructure/llm/gateway.py`, `src/agentdev/application/splitter.py`, `tests/unit/test_escalation_and_splitter.py`, `tests/unit/test_gateway_and_safety.py`, `.agents/prompts/wave-2b-escalation-safety-and-breaker.md`.
- **Edit:** `pyproject.toml`, `src/agentdev/__init__.py`, `src/agentdev/domain/__init__.py`, `src/agentdev/infrastructure/llm/__init__.py`, `src/agentdev/application/__init__.py`, `tests/unit/test_config_and_cli.py`, `specs/000-architecture-and-governance.md`, `specs/003-escalation-safety-and-breaker-spec.md`, `README.md`, `docs/SYNC_CONTEXT.md`.

## Block 2 — Exact Contracts & Edge Cases
- Strictly isolated per-tier `BudgetRouter` instances sharing one `SQLiteQuotaLedger` (`300s` TTL for local Tier 1).
- Mandatory `sanitize_for_cloud()` (`CodeAndEnvRedactor` + code-aware `InputGuard`) before any Tier 2/3 call; rejects external prompt injection with zero provider calls.
- Pure `decide_reflection()` separating infra vs. capacity vs. safety failures and gating Tier 3 behind `tier3_auto_budget_micro_usd > 0`.
- `plan_ast_chunks()` / `split_task_into_subtasks()` splitting large files into balanced child subtasks (`WAITING_SUBTASKS`).

## Block 3 — Verification Gate
- `pip install -e ".[dev]" --no-deps`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, `python -m agentdev --version` (`agentdev 0.2.0`).
- 1 atomic English Conventional Commit: `feat(escalation): integrate agentkit tiered gateway, cloud safety gate, ast splitter, and release v0.2.0`.
