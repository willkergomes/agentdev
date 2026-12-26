# Spec 006 — Forensic Field Fixes, Autonomous Runner Wiring, AI Queue Planner & Live Logs

**Status:** In Progress (`Wave 4.5A` implemented; `Wave 4.5B` & `Wave 4.5C` queued before `v1.0.0`)

## 1. Forensic Field Fixes & `local_dev_agent.py` Parity (`Wave 4.5A`)

Grounded in real field runs recorded under `~/.agentdev/state.db` against `wenna-web`:

1. **Docstring Line Wrapping (`E501`) & Byte-Exact Rollback (`F1`):**
   - `insert_docstring_in_source(..., max_line_length=100)` wraps prose lines via `textwrap.wrap` respecting function body indentation and preserves the source file's original newline style (`\n` vs. `\r\n`).
   - `run_docstrings` captures `original_bytes = target.read_bytes()`, writes updated text with `newline=""`, and restores `target.write_bytes(original_bytes)` on any `ruff` failure so Windows LF files are never dirtied with CRLF.
2. **Target `.venv` Auto-Detection (`F4`):**
   - `detect_project_venv_python(repo_path)` probes `.venv/Scripts/python.exe` (Windows) and `.venv/bin/python` (POSIX). Used automatically in `project add` and as runner fallback.
3. **Directory Scope Expansion & `context` Digest (`F3`):**
   - `expand_target_paths(repo_root, raw_target)` recursively discovers eligible `*.py` files inside directories (filtered by `ProtectedPathPolicy`), enabling `--target src/wenna/domain`.
   - `context` task generates deterministic Markdown digest (`git log --oneline -n 10` + tests list + AST repo-map) at `docs/.local_context_digest.md` (Tier 0).
4. **JSON Queue Import (`local_queue.json` migration):**
   - `import_json_queue(session, project, queue_file)` reads via `utf-8-sig` (Windows PowerShell 5.1 BOM-safe), groups enabled tasks by `group` slug, and creates one `GoalORM` per group with expanded `READY` `TaskORM` rows.
   - CLI: `agentdev goal import-queue <project_slug> --file <queue.json> [--push-and-pr]`.
5. **Accurate `GoalORM.status` & Idempotent `GitDeliveryORM` (`F3`):**
   - `SingleWorkerRunner` upserts `GitDeliveryORM` by `(goal_id, branch_name)` instead of inserting duplicates on re-runs.
   - Final `GoalORM.status` evaluates ALL `TaskORM` rows of the goal in SQLite (`SUCCEEDED` only if every task succeeded and no circuit-breaker stop; `BLOCKED_HUMAN` if any task is `BLOCKED_HUMAN`; else `FAILED`).
6. **Module Size Hygiene:**
   - `python_toolchain.py` modularized via `coverage_runner.py` and `context_digest.py`; `cli/main.py` modularized via `cli/commands_goal.py` so every non-vendored file stays comfortably below `450` lines.

## 2. Full Autonomous Runner Wiring (`Wave 4.5B`)

- Replace single-shot execution in `SingleWorkerRunner` with the full `Execute -> Verify -> Reflect` loop:
  - Retry on the same tier up to `max_retries_per_tier` with compact verifier error feedback.
  - Automatic AST splitting (`split_task_into_subtasks`) on `CAPACITY_SCOPE` / files `> 400` lines, with parent `WAITING_SUBTASKS -> SUCCEEDED` rollup once all child subtasks succeed.
  - Optional `TieredModelGateway` escalation via `decide_reflection()`, parking Tier 3 or capped tasks cleanly in `BLOCKED_HUMAN`.
  - Persist `GateRunORM` rows (`ast_guard`, `ruff`, `pytest`), `AttemptORM.diff_unified` / `diff_lines_changed`, integer `baseline_cloud_cost_micro_usd`, and `cloud_tokens_saved` **only** when a task succeeds.
  - Honor `cooldown_seconds` between tasks inside a goal.

## 3. Structured Execution Logs (`Wave 4.5B/C`)

- Persist UTF-8, secret-redacted streaming execution logs under `~/.agentdev/logs/`:
  - `worker-<worker_id>.log` (daemon lifecycle, heartbeats, active window, IPC commands).
  - `task-<task_id>.log` (tier, prompt/response sizes, `tk/s`, gate stdout/stderr, rollback/split/escalation decisions).
- CLI: `agentdev logs (--task ID | --worker ID) [--lines N] [--follow]`.
- Streamlit UI: live log viewer for running workers and tasks, plus Attempt Diff & Gate Log Inspector.

## 4. AI & Deterministic Queue Planner (`Wave 4.5C`)

- `QueuePlannerService` analyzes a project's AST repo-map and gaps using either:
  - **Tier 0 (Deterministic):** discovers undocumented modules, lint issues, and oversized files (`> 400` lines).
  - **Advanced Model Tier (LLM):** proposes a structured queue (parsed via `agentkit.structured.extract_json` and validated by `ProtectedPathPolicy`) assigning `task_type`, `target_path`, `recommended_tier`, `recommended_depth`, `priority`, and `rationale`.
- Exposed in both CLI (`agentdev goal plan <project_slug> --scope <dir> [--with-llm] [--enqueue]`) and Streamlit UI (queue builder tab with preview, edit, and one-click enqueue).
