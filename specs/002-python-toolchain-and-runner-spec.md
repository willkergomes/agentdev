# Spec 002 — Python Toolchain, Unattended Local LLM & Single-Worker Runner

**Status:** Implemented (`Wave 1C` + `Wave 1D`, baseline `v0.1.0`)

## 1. Unattended `LlamaServerClient` (`src/agentdev/infrastructure/llm/llama_server.py`)

- Default base URL: `http://127.0.0.1:8080/v1`.
- Dedicated unattended defaults: `timeout_seconds = 180.0`, `max_tokens = 1536` (never inherit short web API timeouts).
- Health check: `GET {base_url}/models` with fallback to `GET {origin}/health`.
- Telemetry: extracts `usage.prompt_tokens`, `usage.completion_tokens`, and `timings.predicted_per_second` (fallback: `output_tokens / (latency_ms / 1000)`).
- Output sanitizers: `strip_thinking_and_fences()` (code extraction) and `strip_thinking_and_outer_fences()` (Markdown drafts).

## 2. AST Safety Guard & Repo-Map (`src/agentdev/infrastructure/toolchains/ast_guard.py`)

- `ast_logic_signature(source)`: strips docstrings on `Module`, `ClassDef`, `FunctionDef`, `AsyncFunctionDef` and dumps normalized AST without positions.
- `verify_docstrings_only_change(original, updated)`: returns `True` iff `updated` compiles and has identical AST logic to `original`.
- `collect_undocumented_functions(source, max_lines=400)`: returns targets sorted bottom-up (`lineno DESC`) so insertions preserve earlier line offsets.
- `build_python_repo_map(worktree, scope)`: deterministic Markdown summary of module docstrings, classes, methods, and function signatures.

## 3. `PythonToolchainAdapter` (`src/agentdev/infrastructure/toolchains/python_toolchain.py`)

- Subprocess hygiene: `_sanitized_env(worktree)` strips host secret keys (`OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `AGENTDEV_GITHUB_PAT`, `GITHUB_TOKEN`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`) and prepends `worktree` to `PYTHONPATH`.
- All target paths pass `ProtectedPathPolicy.validate_read/write`.
- Operations:
  - `run_lint_fix` (Tier 0): `ruff check --fix` + `ruff check` verification with snapshot rollback.
  - `run_docstrings` (Tier 1): bottom-up injection, per-function AST Safety Guard, final `ruff check`, rollback on failure.
  - `run_docs_draft` (Tier 1): enforces `<= 400` lines and `<= 16_000` chars; rejects LLM output containing local absolute paths (`C:\`, `D:\`).
  - `run_coverage_tests` (Tier 1): runs `pytest --cov=<relative_parent> --cov-report=json:.agentdev_cov.json`, resolves `coverage.json` paths relative to `worktree`, writes `tests/unit/test_auto_<stem>.py`, validates `ast.parse` + `ruff check` + `pytest`, deletes test on any failure, and removes `.agentdev_cov.json` in `finally`.

## 4. `SingleWorkerRunner` & CLI (`src/agentdev/application/runner.py`, `src/agentdev/cli/main.py`)

- Enforces `min(goal.max_tasks, limits.max_tasks_per_run)`, `min(goal.max_wall_minutes, limits.max_wall_minutes)`, and `limits.max_consecutive_failures`.
- Records `AttemptORM`, `LlmCallORM` (`actual_cost_micro_usd=0`, `cloud_tokens_saved=in+out` on Tier 1 OK), and `GitDeliveryORM`.
- Commits atomically per task on the isolated worktree branch; pushes and opens/reuses Draft PR when `goal.push_and_pr=True` and `commits_count >= 1`.
- CLI surface (`v0.1.0`): `--version`, `init`, `status`, `project add/list`, `goal add/list`, `run-once`.
