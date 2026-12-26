# Wave 4.5B — Autonomous Feedback Loop Wiring, AI Queue Planner & Live Logs (`v0.5.0`)

Archived 3-Block Executor Prompt for Wave 4.5B implementing [`specs/006-autonomous-planner-wiring-and-logs-spec.md`](../../specs/006-autonomous-planner-wiring-and-logs-spec.md) §§2–4.

## Block 1 — Scope & Files
- **Create:** `src/agentdev/infrastructure/logging_store.py`, `src/agentdev/application/reflection_runner.py`, `src/agentdev/application/planner.py`, `src/agentdev/cli/commands_plan_logs.py`, `src/agentdev/ui/tabs_ops.py`, `tests/unit/test_autonomous_wiring_logs_and_planner.py`, `.agents/prompts/wave-4-5b-autonomous-wiring-planner-and-logs.md`.
- **Edit:** `src/agentdev/application/__init__.py`, `src/agentdev/application/runner.py`, `src/agentdev/worker/daemon.py`, `src/agentdev/cli/main.py`, `src/agentdev/ui/__init__.py`, `src/agentdev/ui/queries.py`, `src/agentdev/ui/app.py`, `pyproject.toml` (`0.5.0`), `src/agentdev/__init__.py` (`0.5.0`), `specs/000`, `specs/006`, `docs/SYNC_CONTEXT.md`.

## Block 2 — Exact Contracts & Edge Cases
- `ExecutionLogger` redacts secrets via `CodeAndEnvRedactor` before writing `worker-<id>.log` and `task-<id>.log`.
- `SingleWorkerRunner` runs a dynamic `while` queue loop: AST auto-split (`> 400` lines) creates child subtasks executed in the SAME run with parent `WAITING_SUBTASKS -> SUCCEEDED` rollup; retries feed previous verifier error back; persists `GateRunORM`, `diff_unified`, `baseline_cloud_cost_micro_usd`, and `cloud_tokens_saved` only on accepted outcomes; applies inter-task `cooldown_seconds`.
- `QueuePlannerService` supports deterministic Tier 0 scanning and LLM JSON planning (`extract_json` + `ProtectedPathPolicy` + optional cloud sanitization) proposing `task_type`, `target_path`, `recommended_tier`, `recommended_depth`, `priority`, and `rationale`.
- CLI adds `agentdev goal plan` and `agentdev logs`; Streamlit UI expands to 5 tabs including Queue Builder / AI Planner and Live Logs / Diff Inspector.

## Block 3 — Verification Gate
- `pip install -e ".[dev]" --no-deps`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, `python -m agentdev --version` (`agentdev 0.5.0`).
- 1 atomic English Conventional Commit: `feat(autonomy,planner,logs): wire feedback loop runner, ai queue planner, live logs, and release v0.5.0`.
