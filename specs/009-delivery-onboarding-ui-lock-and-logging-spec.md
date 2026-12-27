# Spec 009 — Delivery Lifecycle, Smart Onboarding, UI Loading Lock & Console Logs

**Status:** Implemented (`Wave 8`, `v0.8.0`)

## 1. Purpose & Design Invariants

Harden overnight multi-project operations with collision-free worktrees, automated PR reconciliation, read-only repository onboarding, UI mutation safety, and real-time worker console logging.

- **Collision-free delivery:** Every goal operates inside its own isolated `git worktree` and branch (`agentdev/<date>-<group>-g<goal_id>`); never reuse a single mutable worktree across unrelated goals.
- **Unpushed-commit protection:** Cleanup refuses to remove a worktree or delete a local branch containing unpushed commits unless explicitly overridden.
- **Read-only onboarding:** Repository profiling reads manifests and `README.md` directly without creating worktrees or mutating target repos; optional LLM enrichment obeys `cloud_sanitize` and falls back cleanly to deterministic Tier 0 extraction.
- **UI & DB safety:** All mutation buttons/forms lock under a global translucent overlay (`ui/loading.py`). SQLite access uses `NullPool`, `PRAGMA busy_timeout=30000`, `run_with_sqlite_retry`, and short-lived transactions.

## 2. SQLite WAL Schema Extension (Alembic `0004_project_profiles`)

### `project_profiles`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `project_id` | `Integer` FK (`projects.id`) unique | One profile per registered project |
| `toolchain` | `String(64)` | Detected toolchain (`python`, `node`, `java`, `generic`, etc.) |
| `tech_stack_json` | `Text` | JSON list of detected frameworks/libraries |
| `purpose` | `Text` | Short repository summary (deterministic or LLM-enriched) |
| `manifest_files_json` | `Text` | Discovered manifest filenames (`pyproject.toml`, `package.json`, etc.) |
| `profiled_at` | `DateTime(tz=True)` | UTC timestamp |

`init_database()` performs an idempotent legacy upgrade check so existing SQLite databases gain `project_profiles` safely without data loss.

## 3. Core Subsystems

### 3.1 Delivery Lifecycle & PR Reconciliation (`application/delivery.py`, `cli/commands_pr.py`)
- Synchronizes `git_deliveries` rows against real disk/git state (`commits_count`, `pushed`, `status`).
- `reconcile_open_prs(auto_cleanup=True)` queries GitHub PR status (`gh` CLI via `GhCliPullRequestAdapter.get_pr_status()` or REST API fallback) and transitions merged/closed PRs to `MERGED_CLEANED` / `CLOSED_CLEANED` while removing the isolated worktree and local `agentdev/*` branch.
- Leaves `OPEN` and `UNKNOWN` deliveries untouched and surfaces spinners + persistent feedback banners in the UI.
- CLI: `agentdev pr list|push|reconcile|sync|cleanup`.

### 3.2 Smart Repo Onboarding (`application/project_signals.py`, `application/project_profiler.py`)
- Extracts toolchain, dependencies, imports, and `README.md` hints deterministically (`utf-8-sig` safe) from `pyproject.toml`, `requirements*.txt`, `package.json`, `pom.xml`/`build.gradle*`, `Dockerfile`, and `README.md`.
- Optional LLM enrichment refines `purpose` and `tech_stack` with fallback to Tier 0 results.
- Automatically discovers and creates bidirectional `project_links` (`depends_on`, `shares_spec`) against already-registered projects.
- CLI: `agentdev project add --auto-profile`, `agentdev project profile <slug|--all> [--with-llm] [--cloud]`.
- UI: `Registered Projects` tab extracted into `src/agentdev/ui/tabs_projects.py` with `Re-profile Selected`, `Re-profile All`, and enriched SVG hover tooltips in `Virtual Office (2D)` and `Dependency Graph`.

### 3.3 Global UI Loading Overlay & Button Lock (`src/agentdev/ui/loading.py`)
- `ui_loading_guard(st, label)` sets session busy flags, mounts a full-screen translucent overlay with spinner, and always releases in `finally`.
- `button_disabled(st, extra=False)` disables buttons and form submits while an operation is active.

### 3.4 Worker Console Logs & 2-Level Unlock (`infrastructure/logging_store.py`, `worker/daemon.py`, `application/worker_recovery.py`)
- Adds `--console-log` and `--log-level {DEBUG,INFO,WARNING,ERROR}` to `agentdev worker` (mirroring secret-redacted logs to stdout alongside `~/.agentdev/logs/`).
- Provides `agentdev worker --unlock <id> [--skip-task] [--force-kill]` and matching sidebar `Manage / Unlock` UI controls.

## 4. Verification Requirements
- Alembic `0004_project_profiles` migration test and `ProjectProfilerService` deterministic + LLM fallback tests.
- Tests covering per-goal worktree isolation, PR reconciliation (`MERGED_CLEANED`/`CLOSED_CLEANED`), and unpushed-commit cleanup guard.
- Unit tests for `ui/loading.py` and parameterized worker console logging (`test_ui_loading_and_worker_logging.py`).
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
