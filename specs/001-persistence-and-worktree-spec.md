# Spec 001 — Persistence (SQLite WAL), Worktrees & Draft PR Delivery

**Status:** Implemented (`Wave 1A` + `Wave 1B`, baseline `v0.1.0`)

## 1. SQLite WAL Engine (`src/agentdev/infrastructure/db/engine.py`)

- URL builder: `build_sqlite_url(db_path)` returns POSIX-normalized `sqlite:///...`.
- Every new SQLite connection executes:
  - `PRAGMA journal_mode=WAL`
  - `PRAGMA synchronous=NORMAL`
  - `PRAGMA foreign_keys=ON`
  - `PRAGMA busy_timeout=5000`
- Session factory uses `expire_on_commit=False`.

## 2. Schema & Alembic (`models.py`, `alembic/versions/0001_initial_schema.py`)

Nine normalized tables with batch-mode SQLite migrations:
- `projects` (`slug` unique, `prompt_language`, `max_tier_allowed`, `tier3_auto_budget_micro_usd`, `protected_paths_json`, `active`)
- `goals` (`goal_type`, `branch_group_slug`, `base_branch`, `push_and_pr`, `max_tasks`, `max_wall_minutes`, `max_cost_micro_usd`)
- `tasks` (self-referencing `parent_task_id`, `depth`, `target_path`, `target_symbol`, `state`, `current_tier`, `priority`, `commit_sha`; indexes `ix_tasks_claimable`, `ix_tasks_parent`)
- `attempts` (append-only `Execute -> Verify -> Reflect` log)
- `llm_calls` (FinOps telemetry with integer `actual_cost_micro_usd`, `baseline_cloud_cost_micro_usd`, `cloud_tokens_saved`, `tokens_per_sec`, `redactions_count`; indexes `ix_llm_calls_project_created`, `ix_llm_calls_tier_created`)
- `gate_runs`, `git_deliveries`, `workers`, `control_commands` (`ix_control_commands_pending`)

**Verification invariant:** Alembic migrations MUST be tested via `subprocess.run([sys.executable, "-m", "alembic", ...])` running `upgrade head -> downgrade base -> upgrade head` against a temporary SQLite DB (`AGENTDEV_DB_URL`).

## 3. Repositories (`repositories.py`)

- `ProjectRepository`: `add`, `get_by_slug`, `list_all(active_only=...)`, `deactivate`.
- `GoalRepository`: `create`, `get`, `list_by_project`.
- `TaskRepository`: `create`, `list_by_goal`, `claim_next_ready()` (orders by `priority ASC, created_at ASC, id ASC`, transitions `READY -> CLAIMED`, sets `started_at`).

## 4. `GitWorktreeAdapter` (`src/agentdev/infrastructure/git/worktree.py`)

- Branch naming: `agentdev/<YYYY-MM-DD>-<slug>` (`build_branch_name`).
- Worktree path: `<worktrees_root>/<project_slug>/<branch_slug>`.
- Protected branches (`main`, `master`, `production`, `develop`) MUST raise on worktree creation, commit, and push.
- Idempotent reuse when worktree exists and matches the expected branch.
- `commit_changes()` stages only explicit task paths, returns `None` when nothing is staged, and commits using Conventional Commits (`build_conventional_commit`).
- `remove_worktree()` removes checkout and prunes stale metadata.

## 5. `GhCliPullRequestAdapter` (`src/agentdev/infrastructure/git/pull_request.py`)

Three-level non-failing delivery chain (Draft PRs only, never auto-merge):
1. **`gh` CLI (primary):** `gh pr view <branch> --json url` (`reused`) → `gh pr create --draft ...` (`draft-created`).
2. **GitHub REST API (fallback):** if `AGENTDEV_GITHUB_PAT` is set and `origin` is GitHub, `POST /repos/{owner}/{repo}/pulls` with `draft: true` (`rest-draft-created`).
3. **Compare URL / local fallback:** `https://github.com/<owner>/<repo>/compare/<base>...<head>?expand=1` (`compare-fallback`) or `compare <base>...<head>` (`local-fallback`).
