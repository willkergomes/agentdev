# Wave 26 (`v0.26.0`) — PR Review Council, Unified Chat, Idempotent PR Comments & `ui-to-pr` Pipeline

> Archived Delta-Spec Prompt executed in `Wave 26`.

## 1. GOAL & SCOPE — Wave 26 (`v0.26.0`)
Implement `specs/026-pr-review-council-and-factory-pipeline-spec.md`. Zero DB migrations. Every `.py` under `src/agentdev/` <= 450 lines (`pull_request.py`, `runner.py`, `council_view.py`), `domain/` 100% pure Python, zero secrets, never auto-merge.

Files created/edited:
- NEW `src/agentdev/domain/factory_pipeline.py` (<= 130 lines, pure Python)
- EDIT `src/agentdev/domain/personas.py` (add `"pr-council"` to `cto` and `ceo` `allowed_task_types`)
- EDIT `src/agentdev/infrastructure/git/pull_request.py` (add `PrCommentResult` + `post_pr_comment`, <= 450 lines)
- EDIT `src/agentdev/infrastructure/git/__init__.py` (export `PrCommentResult`)
- NEW `src/agentdev/application/pr_review_council.py` (<= 240 lines)
- EDIT `src/agentdev/application/task_dispatch.py` (dispatch `"pr-council"` with optional `session_factory` & `pr_adapter`)
- EDIT `src/agentdev/application/runner.py` (pass `session_factory=self._session_factory, pr_adapter=self._pr_adapter` — MUST STAY <= 450 lines)
- EDIT `src/agentdev/cli/commands_pr.py` (add `pr review` and `pr pipeline` subcommands)
- EDIT `src/agentdev/ui/council_view.py` (add compact **PR Review Council** trigger card in `Deliberate -> Sessions`, <= 450 lines)
- NEW `tests/unit/test_pr_review_council_and_pipeline.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/026-pr-review-council-and-factory-pipeline-spec.md` to `required_files`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.25.0` -> `0.26.0`)
- EDIT `specs/026-pr-review-council-and-factory-pipeline-spec.md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (`v0.26.0` + Software Factory `pr pipeline` / `pr review` guide), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-26-pr-review-council-and-factory-pipeline.md`

## 2. EXACT CONTRACTS & EDGE CASES
- `domain/factory_pipeline.py`:
  - `PrReviewVerdict(approved: bool, status: str, blocking_roles: tuple[str, ...], summary: str)` (`"APPROVE_PR" | "REQUEST_CHANGES"`).
  - `build_council_pr_comment_marker(delivery_id: int, cycle: int) -> str` -> `f"<!-- agentdev-council:delivery={delivery_id}:cycle={cycle} -->"`.
  - `evaluate_pr_review_verdict(*, qa_passed: bool, arch_passed: bool, visual_passed: bool) -> PrReviewVerdict`.
  - `FACTORY_PIPELINE_PRESETS = {"ui-to-pr": ("ui-audit", "qa-verify", "pr-council"), "code-to-pr": ("bugfix", "qa-verify", "pr-council")}` + `list_factory_pipeline_presets()`.
- `pull_request.py`:
  - `PrCommentResult(ok: bool, mode: str, url: str | None = None, detail: str = "")`.
  - `GhCliPullRequestAdapter.post_pr_comment(repo_or_worktree, *, branch, body, marker="") -> PrCommentResult`:
    1. Try `gh pr view <branch> --json comments`; if `marker` already appears in any comment body return `PrCommentResult(True, "gh-skipped-dup")`. Else run `gh pr comment <branch> --body <body>` -> `PrCommentResult(True, "gh-created")`.
    2. Fallback to GitHub REST (`AGENTDEV_GITHUB_PAT` + `extract_github_owner_repo`): `GET /pulls?head=<owner>:<branch>&state=all` -> find PR number; `GET /issues/<num>/comments`; if `marker` found `PATCH /issues/comments/<cid>` (`"rest-updated"`), else `POST /issues/<num>/comments` (`"rest-created"`).
    3. Offline / no PAT -> `PrCommentResult(False, "skipped", detail=...)`. Keep `pull_request.py <= 450` lines.
- `application/pr_review_council.py`:
  - `PrReviewCouncilResult(council_session_id, delivery_id, verdict, delivery_status, comment_mode, loopback_task_ids, markdown)`.
  - `PrReviewCouncilService(session_factory, *, pr_adapter=None, logs_dir=None)`:
    - `run_for_goal(goal_id, *, delivery_id=None, post_comment=True, dry_run=False)`: collects latest `ui-audit`, `qa-verify`, `pr-diff-audit` task states/payloads; evaluates `evaluate_pr_review_verdict(...)`; creates `CouncilSessionORM` + 4 structured `CouncilMessageORM` turns (`designer`, `architect`, `qa`, `cto`/`arbiter`); updates `GitDeliveryORM.status` to `"APPROVED_READY_FOR_MERGE"` or `"CHANGES_REQUESTED"` (never auto-merge!); posts idempotent PR comment when `post_comment and not dry_run` and delivery has a `pr_url`; on `REQUEST_CHANGES` spawns bounded loopback (`developer` `bugfix` + `WAITING_DEPS` `qa-verify`) if `review_cycle < goal.max_review_cycles`.
    - `run_for_delivery(delivery_id, *, post_comment=True, dry_run=False)`.
  - `enqueue_factory_pipeline(session, project, *, preset, target, title="", group_slug="", push_and_pr=True, max_review_cycles=2) -> tuple[int, list[int]]`: creates `GoalORM` + chained `TaskORM` DAG (`READY` -> `WAITING_DEPS` -> `WAITING_DEPS`) with appropriate default `role_id`s (`designer`/`developer`, `qa`, `cto`).
- `task_dispatch.py`: handle `"pr-council"` using optional `session_factory` & `pr_adapter` keywords (if `session_factory is None`, return informative failed `ToolchainOutcome` cleanly).
- `cli/commands_pr.py`: add `pr review <delivery_id> [--no-comment] [--dry-run] [--home PATH]` and `pr pipeline <project_slug> --preset ui-to-pr|code-to-pr --target <path_or_route> [--title TEXT] [--group SLUG] [--push-and-pr] [--max-cycles 2] [--home PATH]`.
- `ui/council_view.py`: add compact **PR Review Council** trigger card in `Deliberate -> Sessions` to select an active delivery and run review (`<= 450` lines).

## 3. VERIFICATION GATE & COMMIT
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_pr_review_council_and_pipeline.py -q`
- Phase 2: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`
- Commit: `feat(factory): add PR review council, idempotent PR comments, and ui-to-pr pipeline preset (v0.26.0)`
