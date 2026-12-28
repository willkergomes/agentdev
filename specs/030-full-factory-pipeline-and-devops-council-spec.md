# Spec 030 — Full Factory Pipeline (`full-ui-to-pr`), `devops` Council Seat & Auto Teardown

**Status:** Implemented (`Wave 30`, `v0.30.0`)

## 1. Purpose & Invariants

Wire together Waves 27–29 into a single autonomous Software Factory preset (`full-ui-to-pr`): **`env-discover -> env-up -> ui-audit -> qa-verify -> pr-council -> env-down`**, with automatic `env-discover` plan/manifest inheritance across stages, a **`devops` seat** in the `PR Review Council`, and guaranteed idle-environment teardown at goal completion.

- **Zero DB migrations.**
- **Zero raw secrets:** `docs/examples/sample-app.audit_manifest.json` references env var names only (`SAMPLE_AUDIT_OPERATOR_EMAIL`, `SAMPLE_AUDIT_OPERATOR_PASSWORD`, `SAMPLE_AUDIT_GUEST_PIN`).
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `application/runner.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-30-full-factory-pipeline-and-devops-council.md`.

## 2. `full-ui-to-pr` Preset & `devops` Verdict (`domain/factory_pipeline.py`)

- Add `"full-ui-to-pr": ("env-discover", "env-up", "ui-audit", "qa-verify", "pr-council", "env-down")` to `FACTORY_PIPELINE_PRESETS`.
- Add optional keyword `devops_passed: bool = True` to `evaluate_pr_review_verdict()`, appending `"devops"` to `blocking_roles` when `False`.

## 3. `devops` Council Seat & Target Propagation (`application/pr_review_council.py`)

- Extend `_ROLES` with `"env-discover": "devops"`, `"env-up": "devops"`, `"env-down": "devops"`.
- In `enqueue_factory_pipeline()`, preserve `clean_target` on `"ui-audit"` even when it is not stage index 0 (e.g., stage 2 in `full-ui-to-pr`).
- In `_collect_evidence()` / `run_for_goal()`, inspect any `env-up` task under the goal (`devops_ok`, `devops_sum`), pass `devops_passed=devops_ok` to `evaluate_pr_review_verdict()`, and persist a `devops` turn in `CouncilMessageORM` whenever an `env-up` task exists in the goal.

## 4. Cross-Stage `env-discover` Inheritance (`application/task_dispatch.py`)

- Add helper `_latest_env_discover_payload(session_factory, goal_id)` returning the parsed `handoff_payload_json` from the latest succeeded `"env-discover"` task in `goal_id`.
- In `"env-up"`, fall back to `env-discover` payload for `start_command`, `migration_command`, `seed_command`, `health_path`, and `expected_fingerprint` when absent on the `"env-up"` task itself.
- In `"ui-audit"`, fall back to `env-discover` payload for `manifest` and `playbook_paths` when absent on the `"ui-audit"` task itself.

## 5. Automatic Idle Environment Teardown (`env_lifecycle.py` & `runner.py`)

- Add `teardown_goal_env_if_idle(session_factory, goal_id: int, *, runtime_root: Path) -> bool` in `application/env_lifecycle.py` calling `EnvLifecycleService(...).env_down(goal_id=goal_id, force=False)` safely.
- Call `teardown_goal_env_if_idle(...)` at the end of `SingleWorkerRunner.run_goal()` after committing terminal status (`SUCCEEDED`, `FAILED`, `BLOCKED_HUMAN`) so idle ephemeral environments are cleaned up immediately.

## 6. CLI & Reference Template

- Verify `agentdev pr pipeline` uses `list_factory_pipeline_presets()` so `--preset full-ui-to-pr` works out of the box.
- Provide `docs/examples/sample-app.audit_manifest.json` documenting the recommended manifest structure for `sample-web` (zero raw secrets).

## 7. Verification Gate

- `tests/unit/test_full_factory_pipeline.py` covering:
  - `full-ui-to-pr` 6-stage chained `WAITING_DEPS` DAG creation and `ui-audit` target preservation.
  - `evaluate_pr_review_verdict(devops_passed=False)` adding `"devops"` to `blocking_roles`.
  - `PrReviewCouncilService.run_for_goal()` recording `devops` council turn when `env-up` task exists.
  - `task_dispatch` inheriting `env-discover` payload into `env-up` and `ui-audit`.
  - `teardown_goal_env_if_idle()` shutting down an idle env and keeping an `IN_USE` env running.
  - Parsing `docs/examples/sample-app.audit_manifest.json` with `AuditManifest.from_dict()`.
  - CLI `agentdev pr pipeline sample-web --preset full-ui-to-pr`.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
