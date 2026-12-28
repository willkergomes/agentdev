# Wave 33.1 (`v0.33.1`) — Dead Code Cleanup, `playbooks.py` Headroom & Roadmap Update

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Invariants: `src/agentdev/domain/` pure Python; every `.py` in `src/agentdev/` `<= 450` lines; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- **DO NOT REMOVE:**
  - `src/agentdev/infrastructure/sandbox.py` (base for future Docker isolation).
  - `src/agentdev/infrastructure/git/issues.py` (planned for Wave 34 CLI/UI exposure).
  - `_vision_base_url` / `_vision_api_key` / `_vision_extra_headers` on `GatewayLlmAdapter` (actively read by `playwright_audit.py::_resolve_llm_endpoint`).
  - `domain/ports.py` protocols, `ui/telemetry.py::clear_telemetry_cache`, `domain/personas.py::is_action_allowed`, `runtime_manager.py::LlamaRouterAdapter.list_loaded_models`.
- Save this prompt to `.agents/prompts/wave-33.1-dead-code-cleanup.md` inside the atomic commit.

## Block 2: Exact Scope
1. **Remove Category 1 (100% unused):**
   - `src/agentdev/ui/tabs_ops.py`: delete `render_pagination_controls` and `render_page_caption`.
   - `src/agentdev/domain/council.py` + `src/agentdev/domain/__init__.py`: delete unused `CouncilDecision` and its re-export.
2. **Remove Category 2 (0 runtime callers in `src/`, update/migrate affected unit tests):**
   - `src/agentdev/ui/queries.py` + `src/agentdev/ui/__init__.py`: delete `load_task_queue` and `load_recent_attempts` (update tests to call `load_task_queue_page` / `load_recent_attempts_page`).
   - `src/agentdev/application/branch_locks.py`: delete `BranchLockService.get_locked_branches` (remove its unit test assertion if any).
   - `src/agentdev/infrastructure/db/repositories.py`: delete `ProjectRepository.deactivate` and `TaskRepository.claim_next_ready` (update/remove their dead-method unit tests).
   - `src/agentdev/infrastructure/db/repositories_llm.py`: delete `LlmProfileRepository.seed_defaults_if_empty` (update tests to use `apply_preset`).
   - `src/agentdev/infrastructure/logging_store.py`: delete `ExecutionLogger.console_enabled` property (update test if asserting it).
3. **Headroom Refactor for `src/agentdev/application/playbooks.py` (currently 450/450):**
   - Extract a small cohesive helper (e.g., report/markdown/scenario persistence or JSONL event writer) into `src/agentdev/application/playbook_io.py` (`<= 100` lines) so `playbooks.py` drops comfortably to `<= 400` lines with zero behavior change.
4. **Docs, Roadmap, Version & Prompt Archive:**
   - Update `docs/ROADMAP.md`: add **Wave 34 (`v0.34.0`) — GitHub Issues Ingestion CLI & UI (`agentdev goal import-issues`)** *(Planned)* noting `GitHubIssueIngestor` (`infrastructure/git/issues.py`) will be exposed via CLI and UI, and mention `sandbox.py` under `v1.0.0` / post-`v1.0.0` Docker isolation.
   - Bump `0.33.0` -> `0.33.1` (`pyproject.toml`, `src/agentdev/__init__.py`).
   - Update `docs/SYNC_CONTEXT.md`.
   - Save this prompt to `.agents/prompts/wave-33.1-dead-code-cleanup.md`.

## Block 3: Verification & Atomic Commit
1. Single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
2. Create **1 atomic commit** (NO `git push`):
   `chore(cleanup): remove unused legacy helpers and trim playbooks.py (v0.33.1)`
3. Return: commit SHA, test/coverage counts, modified/deleted symbols, new line counts for `playbooks.py` / `playbook_io.py` / `queries.py`, and any caveats.
