"""Unit and integration tests for Wave 22 branch and worktree lease locks."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, select

from agentdev.application import (
    BranchLockService,
    DeliveryLifecycleService,
    SingleWorkerRunner,
    unlock_worker,
)
from agentdev.application.model_router import select_ready_goal_ids_with_affinity
from agentdev.cli.main import main
from agentdev.domain.locks import (
    DEFAULT_BRANCH_LEASE_TTL_SECONDS,
    build_lock_owner_token,
    is_lease_expired,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, create_sqlite_engine, init_database
from agentdev.infrastructure.db.models import BranchLockORM, GitDeliveryORM, WorkerORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.git import (
    GhCliPullRequestAdapter,
    GitWorktreeAdapter,
    PrStatus,
    build_branch_name,
    slugify_branch_segment,
)
from agentdev.ui.tabs_workers import render_workers_manager_tab

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), text=True, capture_output=True, check=True
    )


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "AgentDev Test"], repo)
    _git(["config", "user.email", "test@agentdev.local"], repo)
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git(["add", "README.md"], repo)
    _git(["commit", "-m", "chore: seed"], repo)
    return repo


def test_domain_lock_helpers_handle_naive_and_aware_datetimes() -> None:
    assert DEFAULT_BRANCH_LEASE_TTL_SECONDS == 300
    tok = build_lock_owner_token("dev-europa", 1234, "slot1")
    assert tok == "dev-europa:1234:slot1"
    assert build_lock_owner_token("", 10, "") == "worker:10:default"

    naive_exp = datetime(2026, 12, 28, 12, 0, 0)
    aware_before = datetime(2026, 12, 28, 11, 59, 59, tzinfo=UTC)
    aware_after = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
    assert is_lease_expired(naive_exp, aware_before) is False
    assert is_lease_expired(naive_exp, aware_after) is True
    aware_late = datetime(2026, 12, 28, 12, 0, 1)
    assert is_lease_expired(naive_exp.replace(tzinfo=UTC), aware_late) is True


def test_acquire_renew_release_sidecar_and_slot_isolation(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    wt_root = tmp_path / "worktrees"
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="Demo App", name="Demo", local_path=str(tmp_path)
            )
            session.commit()
            proj_id, proj_slug = proj.id, proj.slug

        svc = BranchLockService(factory, worktrees_root=wt_root)
        branch = "agentdev/2026-12-28-g1-core"
        tok_a = build_lock_owner_token("dev-europa", os.getpid(), "slot-a")
        tok_b = build_lock_owner_token("dev-europa", os.getpid(), "slot-b")
        now = datetime.now(UTC)

        acq_a = svc.acquire(
            proj_id, proj_slug, branch, wt_root / "demo-app" / "b1",
            worker_id="dev-europa", owner_token=tok_a, ttl_seconds=60, now=now,
        )
        assert acq_a.acquired is True
        assert acq_a.reclaimed_stale is False
        assert acq_a.lock is not None

        sidecar = (
            wt_root
            / slugify_branch_segment(proj_slug)
            / ".locks"
            / f"{slugify_branch_segment(branch)}.lock.json"
        )
        assert sidecar.is_file()
        assert json.loads(sidecar.read_text(encoding="utf-8"))["owner_token"] == tok_a

        # Distinct owner_token (even same worker_id/PID) must be rejected.
        acq_b = svc.acquire(
            proj_id, proj_slug, branch, wt_root / "demo-app" / "b1",
            worker_id="dev-europa", owner_token=tok_b, ttl_seconds=60, now=now,
        )
        assert acq_b.acquired is False
        assert acq_b.holder is not None and acq_b.holder.owner_token == tok_a

        # Re-entrant renew by same owner_token succeeds and extends lease.
        later = now + timedelta(seconds=30)
        renew_acq = svc.acquire(
            proj_id, proj_slug, branch, wt_root / "demo-app" / "b1",
            worker_id="dev-europa", owner_token=tok_a, ttl_seconds=120, now=later,
        )
        assert renew_acq.acquired is True
        assert renew_acq.reclaimed_stale is False
        assert renew_acq.lock is not None
        assert renew_acq.lock.lease_expires_at == later + timedelta(seconds=120)

        assert svc.renew(proj_id, branch, tok_b, ttl_seconds=300, now=later) is False
        assert svc.renew(proj_id, branch, tok_a, ttl_seconds=300, now=later) is True
        assert svc.is_locked(proj_id, branch, now=later) is not None
        assert svc.get_locked_branches(project_id=proj_id, now=later) == {(proj_id, branch)}

        # Non-owner release is rejected; owner release removes row + sidecar.
        bad_rel = svc.release(proj_id, branch, tok_b)
        assert bad_rel.released is False and bad_rel.status == "NOT_OWNER"
        assert sidecar.is_file()

        ok_rel = svc.release(proj_id, branch, tok_a)
        assert ok_rel.released is True and ok_rel.status == "RELEASED"
        assert not sidecar.exists()
        assert svc.is_locked(proj_id, branch, now=later) is None
        assert svc.release(proj_id, branch, tok_a).status == "NOT_FOUND"
    finally:
        engine.dispose()


def test_stale_reclaim_and_force_release_live_pid_guard(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    wt_root = tmp_path / "worktrees"
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="demo", name="Demo", local_path=str(tmp_path)
            )
            session.commit()
            proj_id = proj.id

        svc = BranchLockService(factory, worktrees_root=wt_root)
        branch = "agentdev/2026-12-28-g2-stale"
        t0 = datetime.now(UTC)

        # 1. Expired lease is reclaimed even if PID is alive (current PID).
        r1 = svc.acquire(
            proj_id, "demo", branch, wt_root / "x",
            worker_id="w1", owner_token="w1:live:1", ttl_seconds=10, pid=os.getpid(), now=t0,
        )
        assert r1.acquired is True
        r2 = svc.acquire(
            proj_id, "demo", branch, wt_root / "x",
            worker_id="w2", owner_token="w2:live:2", ttl_seconds=60,
            pid=os.getpid(), now=t0 + timedelta(seconds=15),
        )
        assert r2.acquired is True and r2.reclaimed_stale is True
        assert r2.holder is not None and r2.holder.worker_id == "w1"

        # 2. Manual force_release refuses to break alive local PID unless force_live=True.
        blocked = svc.force_release(proj_id, branch, force_live=False)
        assert blocked.released is False and blocked.status == "BLOCKED_LIVE_PID"
        assert r2.lock is not None and r2.lock.lock_id is not None
        blocked_id = svc.force_release_by_id(r2.lock.lock_id, force_live=False)
        assert blocked_id.released is False and blocked_id.status == "BLOCKED_LIVE_PID"

        forced = svc.force_release(proj_id, branch, force_live=True)
        assert forced.released is True and forced.status == "RELEASED"

        # 3. Dead local PID is treated as stale and reclaimed automatically.
        r3 = svc.acquire(
            proj_id, "demo", branch, wt_root / "x",
            worker_id="w-dead", owner_token="w-dead:999999:1",
            hostname=socket.gethostname(), pid=999999, ttl_seconds=300, now=t0,
        )
        assert r3.acquired is True
        assert svc.is_locked(proj_id, branch, now=t0) is None
        r4 = svc.acquire(
            proj_id, "demo", branch, wt_root / "x",
            worker_id="w-new", owner_token="w-new:live:1",
            pid=os.getpid(), ttl_seconds=300, now=t0,
        )
        assert r4.acquired is True and r4.reclaimed_stale is True

        # 4. unlock_worker releases dead-PID worker locks cleanly, keeping alive locks safe.
        with factory() as session:
            session.add(
                WorkerORM(
                    worker_id="w-ghost", hostname=socket.gethostname(), pid=999999,
                    status="BUSY", last_heartbeat_at=t0,
                )
            )
            session.commit()
        svc.acquire(
            proj_id, "demo", "agentdev/2026-12-28-g9-ghost", wt_root / "g",
            worker_id="w-ghost", owner_token="w-ghost:999999:1",
            hostname=socket.gethostname(), pid=999999, ttl_seconds=300, now=t0,
        )
        unlock_res = unlock_worker(factory, "w-ghost", force_kill=False)
        assert "released 1 lock(s)" in unlock_res.note
        with factory() as session:
            assert (
                session.scalar(select(BranchLockORM).where(BranchLockORM.worker_id == "w-ghost"))
                is None
            )
        # release_all_for_worker skips alive local PID unless force_live=True
        assert svc.release_all_for_worker("w-new", force_live=False) == 0
        assert svc.list_active_locks(project_id=proj_id, now=t0)[0].worker_id == "w-new"
        assert svc.release_all_for_worker("w-new", force_live=True) == 1
        assert svc.list_active_locks(project_id=proj_id, now=t0) == []
    finally:
        engine.dispose()


def test_delivery_guards_runner_skip_and_affinity_skip(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    wt_root = tmp_path / "worktrees"
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add(slug="demo", name="Demo", local_path=str(repo))
            g1 = GoalRepository(session).create(
                project_id=proj.id, title="Goal 1", goal_type="lint-fix",
                branch_group_slug="locked-grp", base_branch="main",
            )
            g2 = GoalRepository(session).create(
                project_id=proj.id, title="Goal 2", goal_type="lint-fix",
                branch_group_slug="free-grp", base_branch="main",
            )
            TaskRepository(session).create(
                goal_id=g1.id, project_id=proj.id, task_type="lint-fix",
                target_path="README.md", state=TaskState.READY.value,
            )
            TaskRepository(session).create(
                goal_id=g2.id, project_id=proj.id, task_type="lint-fix",
                target_path="README.md", state=TaskState.READY.value,
            )
            branch_1 = build_branch_name(g1.branch_group_slug, goal_id=g1.id)
            wt_1 = GitWorktreeAdapter(wt_root).ensure_worktree(
                repo, branch_1, "main", project_slug=proj.slug
            )
            (wt_1 / "change.txt").write_text("hi\n", encoding="utf-8")
            GitWorktreeAdapter(wt_root).commit_changes(wt_1, [wt_1 / "change.txt"], "feat: change")
            delivery = GitDeliveryORM(
                project_id=proj.id, goal_id=g1.id, worktree_path=str(wt_1),
                branch_name=branch_1, base_branch="main", status="PR_OPEN", pushed=True,
            )
            session.add(delivery)
            session.commit()
            proj_id, g1_id, g2_id, d_id = proj.id, g1.id, g2.id, delivery.id

        locks = BranchLockService(factory, worktrees_root=wt_root)
        acq = locks.acquire(
            proj_id, "demo", branch_1, wt_1,
            worker_id="dev-other", owner_token="dev-other:live:1", ttl_seconds=300,
        )
        assert acq.acquired is True

        # Scheduler skips locked g1 and selects free g2.
        with factory() as session:
            selected = select_ready_goal_ids_with_affinity(session, parallel_slots=2)
        assert selected == [g2_id]

        # Runner returns cleanly without mutating worktree when locked.
        summary = SingleWorkerRunner(
            factory, worktrees_root=wt_root, worker_id="dev-runner"
        ).run_goal(g1_id)
        assert summary.tasks_ok == 0 and summary.tasks_failed == 0
        assert summary.stop_reason is not None
        assert "Branch locked by dev-other" in summary.stop_reason

        # Delivery cleanup/push/reconcile respect active lock.
        class _MergedPrAdapter(GhCliPullRequestAdapter):
            def get_pr_status(self, repo_path: Path, *, branch: str) -> PrStatus:
                return PrStatus(state="MERGED", url="https://example/pr/1", merged=True)

        delivery_svc = DeliveryLifecycleService(
            factory, worktrees_root=wt_root, pr_adapter=_MergedPrAdapter()
        )
        cln = delivery_svc.cleanup_delivery(d_id, force=True, force_live=False)
        assert cln.status == "LOCKED_BY_WORKER" and cln.cleaned is False
        assert wt_1.exists()

        push_res = delivery_svc.push_and_open_pr(d_id)
        assert push_res.status == "LOCKED_BY_WORKER"

        rec = delivery_svc.reconcile_open_prs(auto_cleanup=True)
        assert len(rec) == 1 and rec[0].cleaned is False
        assert "LOCKED_BY_WORKER" in rec[0].detail
        assert wt_1.exists()
    finally:
        engine.dispose()


def test_cli_pr_locks_and_unlock_and_ui_locks_panel(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "agentdev-home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    assert main(["project", "add", "demo", "--path", str(fake_repo), "--home", str(home)]) == 0
    capsys.readouterr()

    assert main(["pr", "locks", "--home", str(home)]) == 0
    assert "(no active locks)" in capsys.readouterr().out

    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).get_by_slug("demo")
            assert proj is not None
            proj_id = proj.id
        svc = BranchLockService(factory, worktrees_root=home / "worktrees")
        acq = svc.acquire(
            proj_id, "demo", "agentdev/2026-12-28-g5-ui", home / "worktrees" / "x",
            worker_id="dev-europa", owner_token="dev-europa:live:1",
            pid=os.getpid(), ttl_seconds=300,
        )
        assert acq.lock is not None and acq.lock.lock_id is not None
        lock_id = acq.lock.lock_id

        assert main(["pr", "locks", "--project", "demo", "--home", str(home)]) == 0
        out = capsys.readouterr().out
        assert f"#{lock_id}" in out and "dev-europa" in out and "ALIVE" in out

        # Blocked without --force-live
        assert main(["pr", "unlock", str(lock_id), "--home", str(home)]) == 1
        assert "BLOCKED_LIVE_PID" in capsys.readouterr().out

        # Smoke test UI panel renders active locks table and honors live-PID guard
        class _Ctx:
            def __enter__(self) -> _Ctx:
                return self

            def __exit__(self, *a: object) -> bool:
                return False

            def markdown(self, *a: object, **kw: object) -> None:
                return None

            def empty(self) -> None:
                return None

            def selectbox(self, label: str, options: list[object], **kw: object) -> object:
                return options[0]

            def text_input(self, *a: object, **kw: object) -> str:
                return ""

            def number_input(self, *a: object, **kw: object) -> int:
                return int(kw.get("value", 1))  # type: ignore[arg-type]

            def checkbox(self, *a: object, **kw: object) -> bool:
                return False

            def button(self, label: str, **kw: object) -> bool:
                return label == "Release Lock"

            def form_submit_button(self, *a: object, **kw: object) -> bool:
                return False

        class _FakeSt:
            def __init__(self) -> None:
                self.session_state: dict[str, Any] = {}
                self.dataframes: list[list[dict[str, Any]]] = []
                self.errors: list[str] = []

            def success(self, *a: object) -> None:
                return None

            def info(self, *a: object) -> None:
                return None

            def error(self, msg: str) -> None:
                self.errors.append(msg)

            def caption(self, *a: object) -> None:
                return None

            def markdown(self, *a: object) -> None:
                return None

            def divider(self) -> None:
                return None

            def form(self, *a: object, **kw: object) -> _Ctx:
                return _Ctx()

            def container(self, *a: object, **kw: object) -> _Ctx:
                return _Ctx()

            def empty(self) -> _Ctx:
                return _Ctx()

            def columns(self, spec: object) -> list[_Ctx]:
                count = spec if isinstance(spec, int) else len(spec)  # type: ignore[arg-type]
                return [_Ctx() for _ in range(count)]

            def dataframe(self, rows: list[dict[str, Any]], **kw: object) -> None:
                self.dataframes.append(rows)

            def selectbox(self, label: str, options: list[object], **kw: object) -> object:
                return options[0]

            def text_input(self, *a: object, **kw: object) -> str:
                return ""

            def number_input(self, *a: object, **kw: object) -> int:
                return int(kw.get("value", 1))  # type: ignore[arg-type]

            def form_submit_button(self, *a: object, **kw: object) -> bool:
                return False

            def button(self, *a: object, **kw: object) -> bool:
                return False

            def rerun(self) -> None:
                return None

        st = _FakeSt()
        render_workers_manager_tab(st, factory, home, home / "logs")
        assert len(st.dataframes) == 1
        assert st.dataframes[0][0]["lock_id"] == lock_id
        assert any("still alive" in e for e in st.errors)

        # Succeeds with --force-live
        assert main(["pr", "unlock", str(lock_id), "--force-live", "--home", str(home)]) == 0
        assert "RELEASED" in capsys.readouterr().out
    finally:
        engine.dispose()


def test_alembic_0010_branch_locks_upgrade_head(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh_alembic.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{db_path.resolve().as_posix()}"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, f"alembic failed:\n{proc.stdout}\n{proc.stderr}"

    engine = create_sqlite_engine(db_path)
    try:
        insp = inspect(engine)
        assert "branch_locks" in insp.get_table_names()
        cols = {c["name"] for c in insp.get_columns("branch_locks")}
        assert {
            "id", "project_id", "branch_name", "worktree_path", "worker_id",
            "owner_token", "hostname", "pid", "goal_id", "reason",
            "acquired_at", "heartbeat_at", "lease_expires_at",
        }.issubset(cols)
        uqs = {uq["name"] for uq in insp.get_unique_constraints("branch_locks")}
        assert "uq_branch_locks_project_branch" in uqs
        idxs = {ix["name"] for ix in insp.get_indexes("branch_locks")}
        assert "ix_branch_locks_expires" in idxs
    finally:
        engine.dispose()
