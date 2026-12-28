# Spec 025 — `qa-verify` on PR Branch, Divergence Guard & Post-Fix Re-Audit

**Status:** Implemented (`Wave 25`, `v0.25.0`)

## 1. Purpose & Invariants

Close the verification loop on the **exact PR branch/worktree** used by `developer`: validate clean-tree and remote-divergence safety, run real project test gates (`ruff` + `pytest` or `ProjectRuntimeEnv.test_cmd`), loop back deterministically to `developer` on failure (capped by `max_review_cycles`), and trigger post-QA `architect` (`pr-diff-audit`) and `designer` (visual re-audit with `is_reaudit=True`, `auto_split=False`) reviews.

- **Zero DB migrations:** Reuses Wave 24 columns (`depends_on_json`, `handoff_payload_json`, `review_cycle`, `max_review_cycles`).
- **Never overwrite human commits:** If the PR branch is behind remote (`behind > 0`) or dirty, `qa-verify` halts cleanly (`block_human=True`) without mutating files.
- **No infinite re-audit loops:** Post-QA visual re-audit sets `is_reaudit=True` and `auto_split=False` so it reports verdict instead of endlessly spawning new `arch-plan` trees.
- **Windows process-tree safety:** `_stop_process()` in `playwright_audit.py` terminates full process trees via `taskkill /PID <pid> /T /F` on Windows (`os.name == "nt"`).
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `application/runner.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-25-qa-verify-and-post-fix-reaudit.md`.

## 2. Branch Sync & Divergence Guard (`infrastructure/git/worktree.py`)

- `BranchSyncStatus` (frozen dataclass): `branch: str`, `clean: bool`, `ahead: int`, `behind: int`, `diverged: bool`, `detail: str`.
- `GitWorktreeAdapter.check_branch_sync(worktree, branch, *, remote="origin", fetch=False) -> BranchSyncStatus`:
  - Optionally runs `git fetch <remote> <branch>` when `fetch=True` (tolerating offline/missing remote cleanly).
  - Checks `git status --porcelain` (`clean = (stdout.strip() == "")`).
  - Checks `git rev-list --left-right --count <remote>/<branch>...HEAD` when tracking ref exists (`behind > 0` => `diverged=True`).

## 3. Personas (`domain/personas.py`)

- Add `"qa-verify"` to `allowed_task_types` of `"qa"` and `"tester"`.
- Add `"pr-diff-audit"` to `allowed_task_types` of `"architect"`.

## 4. `qa-verify` Executor (`application/qa_verifier.py`, `<= 210` lines)

- `QaGateEvidence` (frozen dataclass): `gate_name: str`, `passed: bool`, `exit_code: int`, `duration_ms: int`, `stdout_excerpt: str`, `stderr_excerpt: str`.
- `QaVerifyResult` (frozen dataclass): `ok: bool`, `summary: str`, `gates: tuple[QaGateEvidence, ...]`, `failure_target_path: str`, `block_human: bool = False`, `diverged: bool = False`.
- `execute_qa_verify(worktree, *, branch, runtime_env_json="{}", python_executable=None, worktrees_adapter=None, fetch_remote=False, dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`:
  - Runs `check_branch_sync()` first; if `not clean` or `diverged`, returns failed `ToolchainOutcome` with `{"qa_passed": False, "block_human": True, "diverged": status.diverged, "summary": status.detail}`.
  - Determines gate commands: `shlex.split(env.test_cmd)` if set, otherwise `[py, "-m", "ruff", "check", "."]` and `[py, "-m", "pytest", "-q"]`.
  - Runs subprocesses with sanitized env (no secret keys, `PYTHONPATH=<worktree>`).
  - Extracts first failing relative `.py` path from pytest/ruff output (`failure_target_path`) for targeted loopback.
  - Returns structured payload: `{"qa_passed": ok, "summary": ..., "gates": [...], "failure_target_path": ..., "block_human": False, "diverged": False}`.

## 5. `pr-diff-audit` (`application/architect_planner.py`)

- `execute_pr_diff_audit(worktree, *, base_branch="main", llm=None, rules_context="", dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`:
  - Inspects `git diff --stat <base_branch>...HEAD` and changed `.py` files.
  - Deterministic checks: module line limit (`<= 450` lines) and `domain/` import purity scan (flagging `sqlalchemy`, `alembic`, `streamlit`, `httpx`, `subprocess`, `pydantic`).
  - Optionally calls `llm.chat()` with bounded diff excerpt (`<= 6000` chars) + `rules_context` for architectural findings; deterministic result stands if `llm is None` or fails.
  - Returns payload `{"audit_passed": bool, "summary": ..., "findings": [...], "changed_files": [...]}`.

## 6. DAG Loopback & Post-QA Re-Audit (`application/task_dag.py`)

- `spawn_qa_failure_loopback(session, *, task, goal, config=None) -> tuple[bool, str, list[int]]`:
  - Inspects `task.handoff_payload_json`. If `block_human` or `diverged` is true, returns `(True, reason, [])` (caller sets `BLOCKED_HUMAN`).
  - Checks `check_review_cycle_limit(task.review_cycle, goal.max_review_cycles)`; if exceeded, returns `(True, reason, [])`.
  - Otherwise spawns:
    1. `developer` `bugfix` task (`depends_on_json=[task.id]`, `review_cycle=task.review_cycle + 1`, `state=READY`, `target_path=failure_target_path or task.target_path`), carrying gate failure excerpt.
    2. Follow-up `qa` `qa-verify` task (`depends_on_json=[fix_task_id]`, `review_cycle=task.review_cycle + 1`, `state=WAITING_DEPS`).
  - Returns `(False, detail, [fix_id, next_qa_id])`.
- Extend `run_post_task_handoffs()`:
  - For `ui-audit`: skip `spawn_visual_defect_handoffs()` if payload has `is_reaudit=True` or `auto_split=False`.
  - For `qa-verify` (on pass, `qa_passed=True`):
    - Spawn `architect` `pr-diff-audit` task (`role_id="architect"`, `depends_on_json=[task.id]`, `state=READY`) if not already present.
    - If goal has any prior `ui-audit` task (not `is_reaudit`), spawn `designer` re-audit `ui-audit` task (`role_id="designer"`, `depends_on_json=[task.id]`, `handoff_payload_json={"is_reaudit": True, "auto_split": False, "source_task_id": task.id}`).

## 7. Dispatch, Runner & Process-Tree Teardown

- `infrastructure/visual/playwright_audit.py`: update `_stop_process()` to use `taskkill /PID <pid> /T /F` when `os.name == "nt"`, falling back to `terminate()`/`kill()` otherwise.
- `application/task_dispatch.py`: dispatch `"qa-verify"` (Tier 0) and `"pr-diff-audit"` (Tier 1/2), storing payloads in `task.handoff_payload_json`.
- `application/runner.py` (`<= 450` lines): on failed `"qa-verify"`, call `spawn_qa_failure_loopback()` (setting `BLOCKED_HUMAN` if halted, or `FAILED` after spawning loopback so the worker runs the fix + re-verify without tripping prematurely).

## 8. Verification Gate

- `tests/unit/test_qa_verify_and_reaudit.py` covering:
  - `check_branch_sync()` (clean, dirty, diverged behind remote).
  - `execute_qa_verify()` (custom `test_cmd`, default `ruff+pytest`, failure target extraction, dirty/diverged block).
  - `spawn_qa_failure_loopback()` (cycle 0->1 loopback + `WAITING_DEPS` qa-verify; `BLOCKED_HUMAN` on exceeded `max_review_cycles` or `diverged`).
  - Post-QA `pr-diff-audit` + `designer` re-audit handoffs, and `is_reaudit=True` preventing infinite defect splitting.
  - `execute_pr_diff_audit()` deterministic domain-purity/line-limit checks + optional LLM summary.
  - `_stop_process()` Windows `taskkill /T /F` call.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
