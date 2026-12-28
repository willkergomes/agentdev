# Wave 30 (`v0.30.0`) — Full `full-ui-to-pr` Factory Pipeline, `devops` Council Seat & Automatic Env Teardown

Archived Delta-Spec Prompt executed for Wave 30 (`specs/030-full-factory-pipeline-and-devops-council-spec.md`).

## 1. Goal & Scope
Implement `specs/030-full-factory-pipeline-and-devops-council-spec.md` (already created, along with `docs/examples/sample-app.audit_manifest.json` and `docs/ROADMAP.md` update). Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines (ESPECIALLY `runner.py` currently 444 lines!), `domain/` 100% pure Python, zero raw secrets.

Files to edit/create:
- EDIT `src/agentdev/domain/factory_pipeline.py` (add `full-ui-to-pr` preset + `devops_passed: bool = True` on `evaluate_pr_review_verdict`)
- EDIT `src/agentdev/application/pr_review_council.py` (add `env-discover`/`env-up`/`env-down` -> `"devops"` in `_ROLES`, preserve `clean_target` on `"ui-audit"` even when stage > 0, include `devops` council seat turn when `env-up` task exists in goal)
- EDIT `src/agentdev/application/task_dispatch.py` (inherit `env-discover` payload into `env-up` and `ui-audit` in same goal)
- EDIT `src/agentdev/application/env_lifecycle.py` (add `teardown_goal_env_if_idle(session_factory, goal_id, *, runtime_root) -> bool`)
- EDIT `src/agentdev/application/runner.py` (call `teardown_goal_env_if_idle` on goal finish after committing terminal status, keep <= 450 lines)
- EDIT `src/agentdev/cli/commands_pr.py` (ensure `--preset` accepts `full-ui-to-pr` dynamically from `list_factory_pipeline_presets()`)
- NEW `tests/unit/test_full_factory_pipeline.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/030-full-factory-pipeline-and-devops-council-spec.md`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.29.0` -> `0.30.0`), `specs/030-...md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (header `v0.30.0` + `full-ui-to-pr` quickstart), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-30-full-factory-pipeline-and-devops-council.md` (archive this exact Delta-Spec Prompt)

## 2. Exact Contracts & Edge Cases
- `domain/factory_pipeline.py`:
  - `FACTORY_PIPELINE_PRESETS["full-ui-to-pr"] = ("env-discover", "env-up", "ui-audit", "qa-verify", "pr-council", "env-down")`.
  - `evaluate_pr_review_verdict(*, qa_passed: bool, arch_passed: bool, visual_passed: bool, devops_passed: bool = True) -> PrReviewVerdict`: prepend/append `"devops"` to `blocking_roles` when `not devops_passed`.
- `application/pr_review_council.py`:
  - `_ROLES` includes `"env-discover": "devops"`, `"env-up": "devops"`, `"env-down": "devops"`.
  - In `enqueue_factory_pipeline()`: set `target_path = clean_target if (idx == 0 or t_type == "ui-audit") else "."`.
  - Collect `env-up` task evidence (`devops_ok`, `devops_sum`); when an `env-up` task exists in the goal, include a `devops` seat turn in `CouncilMessageORM` and pass `devops_passed=devops_ok` to `evaluate_pr_review_verdict()`.
- `application/task_dispatch.py`:
  - Helper `_latest_env_discover_payload(session_factory, goal_id) -> dict[str, Any]` reading latest succeeded `"env-discover"` task's `handoff_payload_json` for `goal_id`.
  - In `"env-up"`, fall back to `env-discover` payload for `start_command`, `migration_command`, `seed_command`, `health_path`, `expected_fingerprint`.
  - In `"ui-audit"`, fall back to `env-discover` payload for `manifest` and `playbook_paths`.
- `application/env_lifecycle.py`:
  - `teardown_goal_env_if_idle(session_factory, goal_id: int, *, runtime_root: Path) -> bool`: wraps `EnvLifecycleService(session_factory, runtime_root=runtime_root).env_down(goal_id=goal_id, force=False)` safely returning `res.stopped`.
- `application/runner.py`:
  - Call `teardown_goal_env_if_idle(self._session_factory, goal.id, runtime_root=home_root / "runtime")` after committing terminal goal status (`SUCCEEDED`/`FAILED`/`BLOCKED_HUMAN`). Keep `runner.py <= 450` lines!

## 3. Verification Gate & Commit
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_full_factory_pipeline.py tests/unit/test_pr_review_council_and_pipeline.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-30-full-factory-pipeline-and-devops-council.md`.
- 1 atomic Conventional Commit in English: `feat(factory): add full-ui-to-pr pipeline, devops council seat, and automatic env teardown (v0.30.0)`.
- NEVER run `git push`.
