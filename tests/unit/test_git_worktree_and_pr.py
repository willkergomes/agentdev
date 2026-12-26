"""Unit and real-git tests for GitWorktreeAdapter and GhCliPullRequestAdapter."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from agentdev.infrastructure.git import (
    GhCliPullRequestAdapter,
    GitError,
    GitWorktreeAdapter,
    build_branch_name,
    build_conventional_commit,
    build_draft_pr_body,
    extract_github_owner_repo,
    slugify_branch_segment,
)


def _git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=True,
    )


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    bare.mkdir()
    repo.mkdir()

    _git(["init", "--bare"], bare)
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "AgentDev Test"], repo)
    _git(["config", "user.email", "test@agentdev.local"], repo)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(["add", "README.md"], repo)
    _git(["commit", "-m", "chore: initial commit"], repo)
    _git(["remote", "add", "origin", str(bare)], repo)
    _git(["push", "-u", "origin", "main"], repo)
    return repo, bare


def test_slug_branch_and_conventional_commit_helpers() -> None:
    assert slugify_branch_segment("Docs / Draft_v1") == "docs-draft-v1"
    assert slugify_branch_segment("   ") == "default"

    ts = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    assert build_branch_name("QA Tests", date_utc=ts) == "agentdev/2026-12-25-qa-tests"

    assert (
        build_conventional_commit("docstrings", "Core Module", "add docstrings")
        == "docs(core-module): add docstrings"
    )
    assert build_conventional_commit("coverage-tests", "db", "add repo tests") == (
        "test(db): add repo tests"
    )
    assert build_conventional_commit("bugfix", "cli", "fix exit code") == (
        "fix(cli): fix exit code"
    )
    assert build_conventional_commit("unknown", "ops", "run cleanup") == (
        "chore(ops): run cleanup"
    )


def test_git_worktree_lifecycle_and_isolation(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_bare_remote(tmp_path)
    adapter = GitWorktreeAdapter(tmp_path / "worktrees")
    branch = build_branch_name("docs")

    for protected in ("main", "master", "production", "develop"):
        with pytest.raises(ValueError, match="Protected branch"):
            adapter.ensure_worktree(repo, protected, "main")

    with pytest.raises(ValueError, match="empty"):
        adapter.ensure_worktree(repo, "   ", "main")

    wt = adapter.ensure_worktree(repo, branch, "main", project_slug="demo-app")
    assert wt.is_dir()
    assert adapter.ensure_worktree(repo, branch, "main", project_slug="demo-app") == wt

    # Modify inside worktree; main repo working tree stays untouched
    target = wt / "notes.md"
    target.write_text("hello worktree\n", encoding="utf-8")
    assert not (repo / "notes.md").exists()
    assert _git(["status", "--porcelain"], repo).stdout.strip() == ""

    assert adapter.commit_changes(wt, [], "chore: empty") is None

    sha = adapter.commit_changes(wt, [target], "docs(notes): add notes")
    assert sha is not None and len(sha) >= 7
    assert adapter.commit_changes(wt, [target], "docs(notes): repeat") is None

    with pytest.raises(ValueError, match="protected branch"):
        adapter.push_branch(wt, "main")

    adapter.push_branch(wt, branch)
    remote_branches = _git(["branch", "--list"], bare).stdout
    assert branch in remote_branches

    # Direct commit on main worktree must be blocked
    with pytest.raises(GitError, match="protected"):
        adapter.commit_changes(repo, [repo / "README.md"], "chore: blocked")

    adapter.remove_worktree(repo, wt)
    assert not wt.exists()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:willkergomes/agentdev.git", ("willkergomes", "agentdev")),
        ("ssh://git@github.com/willkergomes/agentdev.git", ("willkergomes", "agentdev")),
        ("https://github.com/willkergomes/agentdev.git", ("willkergomes", "agentdev")),
        ("https://github.com/willkergomes/agentdev", ("willkergomes", "agentdev")),
        ("https://gitlab.com/group/project.git", None),
        ("", None),
    ],
)
def test_extract_github_owner_repo(url: str, expected: tuple[str, str] | None) -> None:
    assert extract_github_owner_repo(url) == expected


def test_build_draft_pr_body() -> None:
    body = build_draft_pr_body(
        group_slug="docs",
        branch="agentdev/2026-12-25-docs",
        base_branch="main",
        commits_count=2,
        task_rows=[{"id": "T-1", "type": "docstrings", "target": "a.py", "status": "OK"}],
    )
    assert "## Summary (`docs`)" in body
    assert "| `T-1` |" in body
    assert "Never auto-merge without human review" in body


def _make_cp(
    returncode: int,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_pr_adapter_modes(tmp_path: Path) -> None:
    branch = "agentdev/2026-12-25-docs"

    # Protected branch blocked
    with pytest.raises(ValueError, match="protected branch"):
        GhCliPullRequestAdapter().create_or_get_draft_pr(
            tmp_path, branch="main", base_branch="main", title="t", body="b"
        )

    # Mode 1: reused via gh CLI
    def runner_reused(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["gh", "pr", "view"]:
            return _make_cp(0, json.dumps({"url": "https://github.com/org/repo/pull/42"}))
        return _make_cp(1)

    url, mode = GhCliPullRequestAdapter(runner=runner_reused, env={}).create_or_get_draft_pr(
        tmp_path, branch=branch, base_branch="main", title="t", body="b"
    )
    assert (url, mode) == ("https://github.com/org/repo/pull/42", "reused")

    # Mode 2: draft-created via gh CLI
    def runner_create(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["gh", "pr", "view"]:
            return _make_cp(1)
        if args[:3] == ["gh", "pr", "create"]:
            return _make_cp(0, "https://github.com/org/repo/pull/43\n")
        return _make_cp(1)

    url, mode = GhCliPullRequestAdapter(runner=runner_create, env={}).create_or_get_draft_pr(
        tmp_path, branch=branch, base_branch="main", title="t", body="b"
    )
    assert (url, mode) == ("https://github.com/org/repo/pull/43", "draft-created")

    # Mode 3: REST API fallback when gh is unavailable
    def runner_no_gh(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        if args[0] == "gh":
            raise FileNotFoundError("gh not installed")
        if args[:3] == ["git", "remote", "get-url"]:
            return _make_cp(0, "git@github.com:willkergomes/agentdev.git\n")
        return _make_cp(1)

    def rest_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-pat"
        body = json.loads(request.content.decode("utf-8"))
        assert body["draft"] is True
        return httpx.Response(201, json={"html_url": "https://github.com/willkergomes/agentdev/pull/9"})

    client = httpx.Client(transport=httpx.MockTransport(rest_handler))
    url, mode = GhCliPullRequestAdapter(
        runner=runner_no_gh,
        env={"AGENTDEV_GITHUB_PAT": "test-pat"},
        http_client=client,
    ).create_or_get_draft_pr(tmp_path, branch=branch, base_branch="main", title="t", body="b")
    assert (url, mode) == ("https://github.com/willkergomes/agentdev/pull/9", "rest-draft-created")

    # Mode 4: compare URL fallback when gh missing and no PAT
    url, mode = GhCliPullRequestAdapter(runner=runner_no_gh, env={}).create_or_get_draft_pr(
        tmp_path, branch=branch, base_branch="main", title="t", body="b"
    )
    assert mode == "compare-fallback"
    assert f"compare/main...{branch}?expand=1" in url

    # Mode 5: local fallback when no gh, no PAT, no GitHub remote
    def runner_local(_args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        return _make_cp(1)

    url, mode = GhCliPullRequestAdapter(runner=runner_local, env={}).create_or_get_draft_pr(
        tmp_path, branch=branch, base_branch="main", title="t", body="b"
    )
    assert (url, mode) == (f"compare main...{branch}", "local-fallback")
