---
skill_id: agentdev-clean-arch-guard
title: AgentDev Clean Architecture Guard
description: Enforce agentdev invariants including pure Python domain/, <=450-line modules, integer micro_usd accounting, InputGuard cloud redaction, and worktree isolation.
task_types: [context, bugfix, refactor, docs-draft]
recommended_max_tier: 2
override_llm_chain: []
max_context_tokens: 16384
min_context_tokens: 0
requires_vision: false
temperature: 0.1
---

# AgentDev Clean Architecture Guard

Preserve `agentdev`'s core architectural and safety invariants on every change.

## Non-Negotiable Rules
1. **Pure Domain:** `src/agentdev/domain/` must never import `sqlalchemy`, `alembic`, `streamlit`, `httpx`, `subprocess`, or `pydantic`.
2. **Module Size Ceiling:** Every `.py` file under `src/agentdev/` MUST stay `<= 450` lines (enforced by `test_architecture_guardrail_module_line_limit`).
3. **Process Separation:** `agentdev ui` reads SQLite WAL and enqueues `control_commands`; long LLM/test loops run exclusively in `agentdev worker`.
4. **Cost & Cloud Safety:** Track money strictly in integer `micro_usd`, pass every Tier 2/3 call through `CodeAndEnvRedactor` + `InputGuard` + `TieredBudgetRouter`, and never touch `.env*` or `docs/vault/`.
5. **Pre-Commit Gates:** Pass `ruff check .`, `mypy src`, and `pytest --cov=agentdev --cov-fail-under=80`, and sync `docs/SYNC_CONTEXT.md`.
