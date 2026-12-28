# Spec 026 — PR Review Council, Unified Chat, Idempotent PR Comments & `ui-to-pr` Pipeline

**Status:** Implemented (`Wave 26`, `v0.26.0`)

## 1. Purpose & Invariants

Close the autonomous Software Factory loop with a structured **PR Review Council** (`designer`, `architect`, `qa`, `cto`/`arbiter`) that reviews all evidence collected on the Goal branch, records the full debate in `council_messages` (visible in **`Deliberate -> Sessions`**), publishes an **idempotent** summary comment to the GitHub Draft PR, and leaves the PR at **`APPROVED_READY_FOR_MERGE`** for explicit human merge (never auto-merge).

- **Zero DB migrations:** Reuses `CouncilSessionORM`, `CouncilMessageORM`, `GitDeliveryORM`, `GoalORM`, and `TaskORM`.
- **Never auto-merge:** Final approved state is `APPROVED_READY_FOR_MERGE`.
- **Idempotent PR comments:** Uses HTML marker `<!-- agentdev-council:delivery=<id>:cycle=<cycle> -->` so repeated runs update/skip instead of spamming duplicate PR comments.
- **Pure domain (`ADR-001`):** `src/agentdev/domain/factory_pipeline.py` (`<= 130` lines) uses pure Python + stdlib only.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `pull_request.py`, `runner.py`, and `council_view.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-26-pr-review-council-and-factory-pipeline.md`.

## 2. Domain Contracts (`domain/factory_pipeline.py`, `domain/personas.py`)

- `PrReviewVerdict` (frozen dataclass): `approved: bool`, `status: str` (`"APPROVE_PR" | "REQUEST_CHANGES"`), `blocking_roles: tuple[str, ...]`, `summary: str`.
- `build_council_pr_comment_marker(delivery_id: int, cycle: int) -> str`
- `evaluate_pr_review_verdict(*, qa_passed: bool, arch_passed: bool, visual_passed: bool) -> PrReviewVerdict`
- `FACTORY_PIPELINE_PRESETS: dict[str, tuple[str, ...]]`:
  - `"ui-to-pr"`: `("ui-audit", "qa-verify", "pr-council")` (initial `ui-audit` auto-splits defects to `arch-plan -> developer`; `qa-verify` runs in `WAITING_DEPS`; `pr-council` deliberates after QA/review).
  - `"code-to-pr"`: `("bugfix", "qa-verify", "pr-council")`.
- `list_factory_pipeline_presets() -> tuple[str, ...]`
- `domain/personas.py`: add `"pr-council"` to `allowed_task_types` of `"cto"` and `"ceo"`.

## 3. Idempotent GitHub PR Comments (`infrastructure/git/pull_request.py`)

- `PrCommentResult` (frozen dataclass): `ok: bool`, `mode: str` (`"gh-created" | "gh-skipped-dup" | "rest-created" | "rest-updated" | "skipped"`), `url: str | None = None`, `detail: str = ""`.
- `GhCliPullRequestAdapter.post_pr_comment(repo_or_worktree, *, branch, body, marker="") -> PrCommentResult`:
  - Tries `gh pr view <branch> --json comments` to skip duplicate `marker`, then `gh pr comment <branch> --body <body>`.
  - Falls back to GitHub REST API (`GET /pulls?head=...`, `GET /issues/<num>/comments` to locate existing `marker`, `PATCH` if found or `POST` if missing) when `AGENTDEV_GITHUB_PAT` is set.
  - Returns `PrCommentResult(ok=False, mode="skipped", detail="...")` cleanly when offline or unauthenticated.

## 4. `application/pr_review_council.py` (`<= 240` lines)

- `PrReviewCouncilResult` (frozen dataclass): `council_session_id: int`, `delivery_id: int | None`, `verdict: str`, `delivery_status: str`, `comment_mode: str`, `loopback_task_ids: tuple[int, ...]`, `markdown: str`.
- `PrReviewCouncilService(session_factory, *, pr_adapter=None, logs_dir=None)`:
  - `run_for_goal(goal_id, *, delivery_id=None, post_comment=True, dry_run=False) -> PrReviewCouncilResult`:
    - Collects latest evidence from `TaskORM` rows under `goal_id` (`ui-audit`, `qa-verify`, `pr-diff-audit`).
    - Evaluates `evaluate_pr_review_verdict(...)`.
    - Creates `CouncilSessionORM` + 4 structured `CouncilMessageORM` turns (`designer`, `architect`, `qa`, `cto`/`arbiter`) persisted in SQLite WAL.
    - Updates `GitDeliveryORM.status` to `"APPROVED_READY_FOR_MERGE"` on `APPROVE_PR` or `"CHANGES_REQUESTED"` on `REQUEST_CHANGES`.
    - When `post_comment and not dry_run` and delivery has a PR URL/branch, posts idempotent comment via `pr_adapter.post_pr_comment()`.
    - When `REQUEST_CHANGES`, respects `max_review_cycles` (via `check_review_cycle_limit`); spawns `developer` fix + `qa-verify` loopback tasks if within limit, or leaves human notice.
  - `run_for_delivery(delivery_id, *, post_comment=True, dry_run=False) -> PrReviewCouncilResult`.
- `enqueue_factory_pipeline(session, project, *, preset, target, title="", group_slug="", push_and_pr=True, max_review_cycles=2) -> tuple[int, list[int]]`:
  - Validates preset (`ui-to-pr` | `code-to-pr`) and creates a `GoalORM` + chained `TaskORM` DAG (`READY` -> `WAITING_DEPS` -> `WAITING_DEPS`).

## 5. Dispatch, Runner, CLI & UI Integration

- `application/task_dispatch.py`: dispatch `"pr-council"` using optional `session_factory` & `pr_adapter` keywords.
- `application/runner.py` (`<= 450` lines): pass `session_factory=self._session_factory, pr_adapter=self._pr_adapter` into `_execute_task()`.
- `cli/commands_pr.py`:
  - `agentdev pr review <delivery_id> [--no-comment] [--dry-run] [--home PATH]`
  - `agentdev pr pipeline <project_slug> --preset ui-to-pr|code-to-pr --target <path_or_route> [--title TEXT] [--group SLUG] [--push-and-pr] [--max-cycles 2] [--home PATH]`
- `ui/council_view.py`: compact **PR Review Council** trigger card in `Deliberate -> Sessions` to select an active delivery and run review (showing verdict + full chat turns below).

## 6. Verification Gate

- `tests/unit/test_pr_review_council_and_pipeline.py` covering:
  - `evaluate_pr_review_verdict()` (`APPROVE_PR` vs `REQUEST_CHANGES`) & comment marker.
  - `GhCliPullRequestAdapter.post_pr_comment()` (gh create, gh duplicate skip, REST POST + PATCH update idempotency, offline skip).
  - `PrReviewCouncilService.run_for_goal()` (4 `CouncilMessageORM` turns, `APPROVED_READY_FOR_MERGE` vs `CHANGES_REQUESTED` + bounded loopback).
  - `enqueue_factory_pipeline()` (`ui-to-pr` & `code-to-pr` chained `WAITING_DEPS` DAG).
  - CLI `agentdev pr review` and `agentdev pr pipeline`.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
