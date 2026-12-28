"""Git delivery lifecycle: push/open Draft PR, reconcile PR status, and cleanup worktrees."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.locks import build_lock_owner_token
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import GitDeliveryORM, GoalORM, ProjectORM
from agentdev.infrastructure.git import (
    GhCliPullRequestAdapter,
    GitError,
    GitWorktreeAdapter,
    build_draft_pr_body,
)
from agentdev.infrastructure.logging_store import ExecutionLogger

from .branch_locks import BranchLockService


@dataclass(frozen=True)
class DeliveryActionResult:
    """Outcome of pushing a delivery branch, reconciling a PR, or cleaning a worktree."""

    delivery_id: int
    project_slug: str
    branch: str
    status: str
    pr_url: str | None
    cleaned: bool
    detail: str


class DeliveryLifecycleService:
    """Manages end-to-end git delivery and post-merge/close cleanup across repositories."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        worktrees_root: Path,
        pr_adapter: GhCliPullRequestAdapter | None = None,
        logs_dir: Path | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._worktrees = GitWorktreeAdapter(worktrees_root)
        self._locks = BranchLockService(session_factory, worktrees_root=worktrees_root)
        self._pr_adapter = pr_adapter or GhCliPullRequestAdapter()
        self._logger = ExecutionLogger(logs_dir) if logs_dir is not None else None

    def _log(self, msg: str) -> None:
        if self._logger is not None:
            self._logger.log_worker("pr-lifecycle", msg)

    def push_and_open_pr(self, delivery_id: int) -> DeliveryActionResult:
        """Push a delivery's worktree branch and open/reuse a Draft PR."""
        with self._session_factory() as session:
            delivery = session.get(GitDeliveryORM, delivery_id)
            if delivery is None:
                raise ValueError(f"Delivery #{delivery_id} not found.")
            proj = session.get(ProjectORM, delivery.project_id)
            goal = session.get(GoalORM, delivery.goal_id)
            if proj is None or goal is None:
                raise ValueError(f"Missing project or goal for delivery #{delivery_id}.")
            wt = Path(delivery.worktree_path)
            branch = delivery.branch_name
            base_branch = delivery.base_branch
            group_slug = goal.branch_group_slug
            goal_title = goal.title
            proj_id = proj.id
            proj_slug = proj.slug

        if not wt.exists():
            return DeliveryActionResult(
                delivery_id, proj_slug, branch, "MISSING_WORKTREE", None, False,
                f"Worktree does not exist: {wt}",
            )

        commits_ahead = self._worktrees.count_commits_ahead(wt, base_branch)
        if commits_ahead < 1:
            return DeliveryActionResult(
                delivery_id, proj_slug, branch, "NO_COMMITS", None, False,
                f"No commits ahead of {base_branch} on {branch}.",
            )

        token = build_lock_owner_token("delivery", os.getpid(), uuid4().hex[:8])
        acq = self._locks.acquire(
            proj_id, proj_slug, branch, wt,
            worker_id="delivery", owner_token=token, ttl_seconds=120, reason="push_pr",
        )
        if not acq.acquired:
            return DeliveryActionResult(
                delivery_id, proj_slug, branch, "LOCKED_BY_WORKER", None, False, acq.detail
            )

        try:
            self._worktrees.push_branch(wt, branch)
            pr_body = build_draft_pr_body(
                group_slug=group_slug,
                branch=branch,
                base_branch=base_branch,
                commits_count=commits_ahead,
                task_rows=[],
            )
            pr_url, pr_mode = self._pr_adapter.create_or_get_draft_pr(
                wt,
                branch=branch,
                base_branch=base_branch,
                title=f"chore(agentdev): {goal_title}",
                body=pr_body,
            )
        except (GitError, ValueError) as exc:
            def _mark_failed() -> None:
                with self._session_factory() as session:
                    row = session.get(GitDeliveryORM, delivery_id)
                    if row is not None:
                        row.status = "PUSH_FAILED"
                        session.commit()

            run_with_sqlite_retry(_mark_failed)
            return DeliveryActionResult(
                delivery_id, proj_slug, branch, "PUSH_FAILED", None, False, str(exc)
            )
        else:
            def _mark_open() -> None:
                with self._session_factory() as session:
                    row = session.get(GitDeliveryORM, delivery_id)
                    if row is not None:
                        row.pushed = True
                        row.pr_url = pr_url
                        row.pr_mode = pr_mode
                        row.status = "PR_OPEN"
                        row.commits_count = max(row.commits_count, commits_ahead)
                        session.commit()

            run_with_sqlite_retry(_mark_open)
            detail = f"Pushed {commits_ahead} commit(s) and opened PR ({pr_mode}): {pr_url}"
            self._log(f"delivery#{delivery_id} ({proj_slug}): {detail}")
            return DeliveryActionResult(
                delivery_id, proj_slug, branch, "PR_OPEN", pr_url, False, detail
            )
        finally:
            self._locks.release(proj_id, branch, token)

    def sync_deliveries(self) -> list[DeliveryActionResult]:
        """Reconcile active DB delivery rows with real worktree existence & git commit counts."""
        terminal = ("MERGED_CLEANED", "CLOSED_CLEANED", "CLEANED")
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(GitDeliveryORM).where(GitDeliveryORM.status.not_in(terminal))
                ).all()
            )
            refs = [
                (
                    d.id,
                    d.project_id,
                    d.worktree_path,
                    d.branch_name,
                    d.base_branch,
                    d.commits_count,
                    d.status,
                    d.pr_url,
                )
                for d in rows
            ]
            slug_map = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}

        results: list[DeliveryActionResult] = []
        for did, pid, wt_str, branch, base_branch, db_commits, db_status, pr_url in refs:
            wt = Path(wt_str)
            slug = slug_map.get(pid, f"#{pid}")
            if not wt.exists():
                def _mark_missing(_did: int = did) -> None:
                    with self._session_factory() as session:
                        row = session.get(GitDeliveryORM, _did)
                        if row is not None and row.status not in terminal:
                            row.status = "CLEANED"
                            session.commit()

                run_with_sqlite_retry(_mark_missing)
                results.append(
                    DeliveryActionResult(
                        delivery_id=did,
                        project_slug=slug,
                        branch=branch,
                        status="CLEANED",
                        pr_url=pr_url,
                        cleaned=True,
                        detail=f"Worktree missing on disk ({wt}); marked CLEANED.",
                    )
                )
                continue

            ahead = self._worktrees.count_commits_ahead(wt, base_branch)
            if ahead != db_commits:
                def _update_count(_did: int = did, _ahead: int = ahead) -> None:
                    with self._session_factory() as session:
                        row = session.get(GitDeliveryORM, _did)
                        if row is not None:
                            row.commits_count = _ahead
                            session.commit()

                run_with_sqlite_retry(_update_count)
                results.append(
                    DeliveryActionResult(
                        delivery_id=did,
                        project_slug=slug,
                        branch=branch,
                        status=db_status,
                        pr_url=pr_url,
                        cleaned=False,
                        detail=f"Synced commits_count {db_commits} -> {ahead}.",
                    )
                )
        return results

    def reconcile_open_prs(self, *, auto_cleanup: bool = True) -> list[DeliveryActionResult]:
        """Check all `PR_OPEN` deliveries; cleanup worktree/branch on `MERGED` or `CLOSED`."""
        with self._session_factory() as session:
            open_rows = list(
                session.scalars(
                    select(GitDeliveryORM).where(GitDeliveryORM.status == "PR_OPEN")
                ).all()
            )
            refs: list[tuple[int, int, str, str, str, str, str]] = []
            for d in open_rows:
                proj = session.get(ProjectORM, d.project_id)
                if proj is None:
                    continue
                refs.append(
                    (
                        d.id,
                        d.project_id,
                        proj.slug,
                        proj.local_path,
                        d.worktree_path,
                        d.branch_name,
                        d.base_branch,
                    )
                )

        results: list[DeliveryActionResult] = []
        for did, pid, slug, local_path, wt_path, branch, base_branch in refs:
            pr_status = self._pr_adapter.get_pr_status(Path(local_path), branch=branch)
            if pr_status.state not in ("MERGED", "CLOSED"):
                results.append(
                    DeliveryActionResult(
                        did, slug, branch,
                        "PR_OPEN" if pr_status.state == "OPEN" else "UNKNOWN",
                        pr_status.url, False, f"PR state is {pr_status.state}.",
                    )
                )
                continue

            cleaned = False
            lock_note = ""
            if auto_cleanup:
                active_lock = self._locks.is_locked(pid, branch)
                if active_lock is not None:
                    lock_note = (
                        f" (LOCKED_BY_WORKER: {active_lock.worker_id} pid={active_lock.pid})"
                    )
                else:
                    wt_ok, br_ok = self._worktrees.cleanup_worktree_and_branch(
                        Path(local_path), Path(wt_path), branch,
                        base_branch=base_branch, force=True,
                    )
                    cleaned = wt_ok and br_ok

            new_status = f"{pr_status.state}_CLEANED" if cleaned else pr_status.state

            def _update(
                *,
                _did: int = did,
                _new_status: str = new_status,
                _pr_state: str = pr_status.state,
                _pr_url: str | None = pr_status.url,
                _cleaned: bool = cleaned,
            ) -> None:
                now = datetime.now(UTC)
                with self._session_factory() as session:
                    row = session.get(GitDeliveryORM, _did)
                    if row is None:
                        return
                    row.status = _new_status
                    if _pr_url:
                        row.pr_url = _pr_url
                    if _cleaned:
                        siblings = list(
                            session.scalars(
                                select(GitDeliveryORM).where(
                                    GitDeliveryORM.project_id == row.project_id,
                                    GitDeliveryORM.branch_name == row.branch_name,
                                    GitDeliveryORM.id != row.id,
                                )
                            ).all()
                        )
                        for sib in siblings:
                            if sib.status not in ("MERGED_CLEANED", "CLOSED_CLEANED"):
                                sib.status = "CLEANED"
                    goal = session.get(GoalORM, row.goal_id)
                    if goal is not None:
                        if _pr_state == "CLOSED" and goal.status in (
                            "RUNNING",
                            "READY",
                            "PLANNED",
                        ):
                            goal.status = "CANCELLED"
                            goal.finished_at = now
                        elif _pr_state == "MERGED" and goal.status != "SUCCEEDED":
                            goal.status = "SUCCEEDED"
                            goal.finished_at = goal.finished_at or now
                    session.commit()

            run_with_sqlite_retry(_update)
            detail = f"PR {pr_status.state}; cleanup={'done' if cleaned else 'skipped'}{lock_note}."
            self._log(f"delivery#{did} ({slug}): {detail}")
            results.append(
                DeliveryActionResult(did, slug, branch, new_status, pr_status.url, cleaned, detail)
            )
        return results

    def cleanup_delivery(
        self, delivery_id: int, *, force: bool = False, force_live: bool = False
    ) -> DeliveryActionResult:
        """Manually remove a delivery's worktree and delete its local agent branch.

        When `force=False`, refuses deletion if unpushed commits exist on the branch.
        Refuses deletion when an active branch lock is held unless `force_live=True`.
        """
        with self._session_factory() as session:
            delivery = session.get(GitDeliveryORM, delivery_id)
            if delivery is None:
                raise ValueError(f"Delivery #{delivery_id} not found.")
            proj = session.get(ProjectORM, delivery.project_id)
            if proj is None:
                raise ValueError(f"Project missing for delivery #{delivery_id}.")
            proj_id = proj.id
            proj_slug = proj.slug
            local_path = Path(proj.local_path)
            wt_path = Path(delivery.worktree_path)
            branch = delivery.branch_name
            base_branch = delivery.base_branch
            pr_url = delivery.pr_url
            pushed = delivery.pushed

        active_lock = self._locks.is_locked(proj_id, branch)
        if active_lock is not None and not force_live:
            return DeliveryActionResult(
                delivery_id, proj_slug, branch, "LOCKED_BY_WORKER", pr_url, False,
                f"Branch locked by {active_lock.worker_id} (pid={active_lock.pid}).",
            )

        if not force and wt_path.exists() and not pushed:
            ahead = self._worktrees.count_commits_ahead(wt_path, base_branch)
            if ahead > 0:
                return DeliveryActionResult(
                    delivery_id=delivery_id,
                    project_slug=proj_slug,
                    branch=branch,
                    status="BLOCKED_UNPUSHED",
                    pr_url=pr_url,
                    cleaned=False,
                    detail=(
                        f"Refused: {ahead} unpushed commit(s) on {branch}. "
                        "Push first or enable force delete."
                    ),
                )

        wt_ok, br_ok = self._worktrees.cleanup_worktree_and_branch(
            local_path,
            wt_path,
            branch,
            base_branch=base_branch,
            force=True,
        )
        cleaned = wt_ok and br_ok

        def _mark_cleaned() -> None:
            with self._session_factory() as session:
                siblings = list(
                    session.scalars(
                        select(GitDeliveryORM).where(
                            GitDeliveryORM.project_id == proj_id,
                            GitDeliveryORM.branch_name == branch,
                        )
                    ).all()
                )
                for sib in siblings:
                    if sib.status not in ("MERGED_CLEANED", "CLOSED_CLEANED"):
                        sib.status = "CLEANED"
                session.commit()

        run_with_sqlite_retry(_mark_cleaned)
        detail = f"worktree_removed={wt_ok}, branch_deleted={br_ok}"
        self._log(f"delivery#{delivery_id} ({proj_slug}): cleaned ({detail})")
        return DeliveryActionResult(
            delivery_id=delivery_id,
            project_slug=proj_slug,
            branch=branch,
            status="CLEANED",
            pr_url=pr_url,
            cleaned=cleaned,
            detail=detail,
        )
