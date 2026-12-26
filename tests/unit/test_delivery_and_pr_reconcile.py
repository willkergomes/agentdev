"""Unit & integration tests for PR status reconciliation, push/PR delivery, and cleanup."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from agentdev.application import DeliveryLifecycleService
from agentdev.cli.main import main
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GitDeliveryORM, GoalORM
from agentdev.infrastructure.db.repositories import GoalRepository, ProjectRepository
from agentdev.infrastructure.git import GhCliPullRequestAdapter, GitWorktreeAdapter


def _git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=True,
    )


def _make_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(["init", "--bare", "-b", "main"], remote)

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "AgentDev Test"], repo)
    _git(["config", "user.email", "test@agentdev.local"], repo)
    _git(["remote", "add", "origin", str(remote)], repo)
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git(["add", "README.md"], repo)
    _git(["commit", "-m", "chore: seed"], repo)
    _git(["push", "-u", "origin", "main"], repo)
    return repo, remote


def test_worktree_count_delete_and_cleanup(tmp_path: Path) -> None:
    repo, _remote = _make_repo_with_bare_remote(tmp_path)
    adapter = GitWorktreeAdapter(tmp_path / "worktrees")
    branch = "agentdev/2026-12-26-cleanup"
    wt = adapter.ensure_worktree(repo, branch, "main", project_slug="demo")
    assert adapter.count_commits_ahead(wt, "main") == 0

    (wt / "a.txt").write_text("hello\n", encoding="utf-8")
    sha = adapter.commit_changes(wt, [wt / "a.txt"], "feat: add a")
    assert sha is not None
    assert adapter.count_commits_ahead(wt, "main") == 1

    with pytest.raises(ValueError, match="protected branch"):
        adapter.delete_local_branch(repo, "main")
    with pytest.raises(ValueError, match="protected branch"):
        adapter.cleanup_worktree_and_branch(repo, wt, "main")

    wt_removed, br_deleted = adapter.cleanup_worktree_and_branch(
        repo, wt, branch, base_branch="main", force=True
    )
    assert wt_removed is True and br_deleted is True
    assert not wt.exists()
    branches = _git(["branch", "--list", branch], repo).stdout.strip()
    assert branches == ""


def test_pr_adapter_get_pr_status_gh_rest_and_unknown(tmp_path: Path) -> None:
    def gh_merged(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=list(args),
            returncode=0,
            stdout=json.dumps(
                {
                    "state": "MERGED",
                    "url": "https://github.com/o/r/pull/7",
                    "reviewDecision": "APPROVED",
                    "mergedAt": "2026-12-26T10:00:00Z",
                }
            ),
            stderr="",
        )

    st_gh = GhCliPullRequestAdapter(runner=gh_merged).get_pr_status(
        tmp_path, branch="agentdev/2026-12-26-x"
    )
    assert st_gh.state == "MERGED"
    assert st_gh.merged is True
    assert st_gh.review_decision == "APPROVED"

    def gh_fail(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        if args[0] == "gh":
            return subprocess.CompletedProcess(list(args), 1, "", "not logged in")
        return subprocess.CompletedProcess(
            list(args), 0, "https://github.com/owner/repo.git\n", ""
        )

    def rest_closed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "state": "closed",
                    "merged_at": None,
                    "html_url": "https://github.com/owner/repo/pull/9",
                }
            ],
        )

    st_rest = GhCliPullRequestAdapter(
        env={"AGENTDEV_GITHUB_PAT": "tok"},
        runner=gh_fail,
        http_client=httpx.Client(transport=httpx.MockTransport(rest_closed)),
    ).get_pr_status(tmp_path, branch="agentdev/2026-12-26-y")
    assert st_rest.state == "CLOSED" and st_rest.merged is False

    st_unk = GhCliPullRequestAdapter(env={}, runner=gh_fail).get_pr_status(
        tmp_path, branch="agentdev/2026-12-26-z"
    )
    assert st_unk.state == "UNKNOWN"


def test_delivery_service_push_reconcile_merged_closed_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _remote = _make_repo_with_bare_remote(tmp_path)
    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    wt_adapter = GitWorktreeAdapter(home / "worktrees")
    b_merged = "agentdev/2026-12-26-merged"
    b_closed = "agentdev/2026-12-26-closed"
    wt_m = wt_adapter.ensure_worktree(repo, b_merged, "main", project_slug="demo")
    wt_c = wt_adapter.ensure_worktree(repo, b_closed, "main", project_slug="demo")
    (wt_m / "m.txt").write_text("merged\n", encoding="utf-8")
    wt_adapter.commit_changes(wt_m, [wt_m / "m.txt"], "feat: merged work")
    (wt_c / "c.txt").write_text("closed\n", encoding="utf-8")
    wt_adapter.commit_changes(wt_c, [wt_c / "c.txt"], "feat: closed work")

    def fake_gh(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if args[0] == "gh" and args[1] == "pr" and args[2] == "view":
            br = args[3]
            if br == b_merged and "--json" in args and "mergedAt" in args[-1]:
                return subprocess.CompletedProcess(
                    list(args),
                    0,
                    json.dumps(
                        {"state": "MERGED", "url": "https://gh/1", "mergedAt": "2026-12-26"}
                    ),
                    "",
                )
            if br == b_closed and "--json" in args and "mergedAt" in args[-1]:
                return subprocess.CompletedProcess(
                    list(args),
                    0,
                    json.dumps({"state": "CLOSED", "url": "https://gh/2", "mergedAt": None}),
                    "",
                )
            return subprocess.CompletedProcess(list(args), 1, "", "none")
        if args[0] == "gh" and args[1] == "pr" and args[2] == "create":
            return subprocess.CompletedProcess(list(args), 0, "https://gh/draft\n", "")
        return subprocess.run(list(args), cwd=str(cwd), text=True, capture_output=True, check=False)

    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(repo))
            g1 = GoalRepository(session).create(
                proj.id, "G1", "docstrings", branch_group_slug="merged"
            )
            g2 = GoalRepository(session).create(proj.id, "G2", "bugfix", branch_group_slug="closed")
            g2.status = "RUNNING"
            d1 = GitDeliveryORM(
                project_id=proj.id,
                goal_id=g1.id,
                worktree_path=str(wt_m),
                branch_name=b_merged,
                base_branch="main",
                status="ACTIVE_WORKTREE",
            )
            d2 = GitDeliveryORM(
                project_id=proj.id,
                goal_id=g2.id,
                worktree_path=str(wt_c),
                branch_name=b_closed,
                base_branch="main",
                status="ACTIVE_WORKTREE",
            )
            session.add_all([d1, d2])
            session.commit()
            d1_id, d2_id, g1_id, g2_id = d1.id, d2.id, g1.id, g2.id

        svc = DeliveryLifecycleService(
            factory,
            worktrees_root=home / "worktrees",
            pr_adapter=GhCliPullRequestAdapter(runner=fake_gh),
            logs_dir=home / "logs",
        )
        r1 = svc.push_and_open_pr(d1_id)
        r2 = svc.push_and_open_pr(d2_id)
        assert r1.status == "PR_OPEN" and r2.status == "PR_OPEN"

        reconciled = svc.reconcile_open_prs(auto_cleanup=True)
        by_id = {r.delivery_id: r for r in reconciled}
        assert by_id[d1_id].status == "MERGED_CLEANED" and by_id[d1_id].cleaned is True
        assert by_id[d2_id].status == "CLOSED_CLEANED" and by_id[d2_id].cleaned is True
        assert not wt_m.exists() and not wt_c.exists()

        with factory() as session:
            g1_row = session.get(GoalORM, g1_id)
            g2_row = session.get(GoalORM, g2_id)
            assert g1_row is not None and g1_row.status == "SUCCEEDED"
            assert g2_row is not None and g2_row.status == "CANCELLED"
    finally:
        engine.dispose()

    assert main(["pr", "list", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "MERGED_CLEANED" in out and "CLOSED_CLEANED" in out

    assert main(["pr", "reconcile", "--home", str(home)]) == 0
    assert "no open PR deliveries" in capsys.readouterr().out


def test_delivery_edge_cases_cleanup_cli_and_ui_loader(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agentdev.ui.graph_state import load_deliveries_page

    repo, _remote = _make_repo_with_bare_remote(tmp_path)
    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    assert main(["pr", "list", "--home", str(home)]) == 0
    assert "(no deliveries)" in capsys.readouterr().out

    wt_adapter = GitWorktreeAdapter(home / "worktrees")
    branch = "agentdev/2026-12-26-manual"
    wt = wt_adapter.ensure_worktree(repo, branch, "main", project_slug="demo")

    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(repo))
            goal = GoalRepository(session).create(proj.id, "G", "lint-fix")
            d_empty = GitDeliveryORM(
                project_id=proj.id,
                goal_id=goal.id,
                worktree_path=str(wt),
                branch_name=branch,
                base_branch="main",
                status="ACTIVE_WORKTREE",
            )
            d_missing = GitDeliveryORM(
                project_id=proj.id,
                goal_id=goal.id,
                worktree_path=str(tmp_path / "does-not-exist"),
                branch_name="agentdev/2026-12-26-missing",
                base_branch="main",
                status="ACTIVE_WORKTREE",
            )
            session.add_all([d_empty, d_missing])
            session.commit()
            d_empty_id, d_missing_id = d_empty.id, d_missing.id

            rows, meta = load_deliveries_page(session, page=1, page_size=10)
            assert len(rows) == 2 and meta.total_items == 2

        svc = DeliveryLifecycleService(
            factory, worktrees_root=home / "worktrees", logs_dir=home / "logs"
        )
        assert svc.push_and_open_pr(d_missing_id).status == "MISSING_WORKTREE"
        assert svc.push_and_open_pr(d_empty_id).status == "NO_COMMITS"
        cln = svc.cleanup_delivery(d_empty_id)
        assert cln.status == "CLEANED" and cln.cleaned is True
    finally:
        engine.dispose()

    assert main(["pr", "push", str(d_missing_id), "--home", str(home)]) == 1
    assert "MISSING_WORKTREE" in capsys.readouterr().out
    assert main(["pr", "cleanup", str(d_missing_id), "--home", str(home)]) == 0
    assert "status=CLEANED" in capsys.readouterr().out
    assert main(["pr", "push", "9999", "--home", str(home)]) == 1
    assert main(["pr", "cleanup", "9999", "--home", str(home)]) == 1
    capsys.readouterr()


def test_per_goal_branch_sync_and_unpushed_cleanup_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from datetime import UTC, datetime

    from agentdev.infrastructure.git import build_branch_name

    assert build_branch_name("default", date_utc=datetime(2026, 12, 26, tzinfo=UTC)) == (
        "agentdev/2026-12-26-default"
    )
    assert build_branch_name(
        "default", date_utc=datetime(2026, 12, 26, tzinfo=UTC), goal_id=14
    ) == "agentdev/2026-12-26-g14-default"

    repo, _remote = _make_repo_with_bare_remote(tmp_path)
    home = tmp_path / "home"
    wt_adapter = GitWorktreeAdapter(home / "worktrees")
    shared_branch = "agentdev/2026-12-26-shared"
    wt = wt_adapter.ensure_worktree(repo, shared_branch, "main", project_slug="demo")
    (wt / "unpushed.txt").write_text("wip\n", encoding="utf-8")
    wt_adapter.commit_changes(wt, [wt / "unpushed.txt"], "feat: unpushed commit")

    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(repo))
            g1 = GoalRepository(session).create(proj.id, "G1", "docstrings")
            g2 = GoalRepository(session).create(proj.id, "G2", "docstrings")
            d1 = GitDeliveryORM(
                project_id=proj.id,
                goal_id=g1.id,
                worktree_path=str(wt),
                branch_name=shared_branch,
                base_branch="main",
                commits_count=0,
                pushed=False,
                status="ACTIVE_WORKTREE",
            )
            d2 = GitDeliveryORM(
                project_id=proj.id,
                goal_id=g2.id,
                worktree_path=str(wt),
                branch_name=shared_branch,
                base_branch="main",
                commits_count=0,
                pushed=False,
                status="ACTIVE_WORKTREE",
            )
            d_gone = GitDeliveryORM(
                project_id=proj.id,
                goal_id=g2.id,
                worktree_path=str(tmp_path / "already-deleted"),
                branch_name="agentdev/2026-12-26-gone",
                base_branch="main",
                commits_count=1,
                pushed=True,
                status="ACTIVE_WORKTREE",
            )
            session.add_all([d1, d2, d_gone])
            session.commit()
            d1_id, d2_id, d_gone_id = d1.id, d2.id, d_gone.id

        svc = DeliveryLifecycleService(
            factory, worktrees_root=home / "worktrees", logs_dir=home / "logs"
        )
        synced = svc.sync_deliveries()
        by_id = {r.delivery_id: r for r in synced}
        assert by_id[d_gone_id].status == "CLEANED"
        assert "0 -> 1" in by_id[d1_id].detail

        # Unpushed guard blocks accidental deletion without force
        blocked = svc.cleanup_delivery(d1_id, force=False)
        assert blocked.status == "BLOCKED_UNPUSHED" and blocked.cleaned is False
        assert wt.exists()

        # Force cleanup removes worktree and cascades CLEANED to sibling legacy row d2
        forced = svc.cleanup_delivery(d1_id, force=True)
        assert forced.status == "CLEANED" and forced.cleaned is True
        assert not wt.exists()
        with factory() as session:
            assert session.get(GitDeliveryORM, d2_id) is not None
            row_d2 = session.get(GitDeliveryORM, d2_id)
            assert row_d2 is not None and row_d2.status == "CLEANED"
    finally:
        engine.dispose()

    assert main(["pr", "sync", "--home", str(home)]) == 0
    assert "already in sync" in capsys.readouterr().out
