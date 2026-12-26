"""Optional GitHub Issue ingestion with mandatory prompt-injection blocking."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.llm.safety import sanitize_for_cloud

from .pull_request import extract_github_owner_repo

CommandRunner = Callable[[Sequence[str], Path], subprocess.CompletedProcess[str]]


def _default_runner(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(args),
        cwd=str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )


@dataclass(frozen=True)
class GitHubIssue:
    """Normalized open GitHub issue eligible for agentdev triage."""

    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    url: str


@dataclass(frozen=True)
class IssueIngestionReport:
    """Summary of ingesting GitHub issues into idempotent goals."""

    enqueued_goal_ids: tuple[int, ...]
    skipped_existing: tuple[int, ...]
    rejected_issues: tuple[tuple[int, str], ...]


def _parse_issue_items(raw_items: Any) -> list[GitHubIssue]:
    if not isinstance(raw_items, list):
        return []
    issues: list[GitHubIssue] = []
    for item in raw_items:
        if not isinstance(item, dict) or "number" not in item:
            continue
        labels_raw = item.get("labels") or []
        labels = tuple(
            str(lb.get("name") if isinstance(lb, dict) else lb)
            for lb in labels_raw
            if lb
        )
        issues.append(
            GitHubIssue(
                number=int(item["number"]),
                title=str(item.get("title") or "").strip(),
                body=str(item.get("body") or "").strip(),
                labels=labels,
                url=str(item.get("html_url") or item.get("url") or "").strip(),
            )
        )
    return issues


class GitHubIssueIngestor:
    """Fetches labeled GitHub issues and enqueues safe, idempotent goals."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        runner: CommandRunner | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._env = env
        self._runner = runner or _default_runner
        self._http_client = http_client

    def _get_pat(self) -> str:
        source = os.environ if self._env is None else self._env
        return source.get("AGENTDEV_GITHUB_PAT", "").strip()

    def fetch_open_issues(
        self,
        worktree: Path,
        *,
        label: str = "agentdev",
        limit: int = 20,
    ) -> list[GitHubIssue]:
        """Fetch open issues with `label` via `gh` CLI or GitHub REST API fallback."""
        try:
            res = self._runner(
                [
                    "gh",
                    "issue",
                    "list",
                    "--label",
                    label,
                    "--state",
                    "open",
                    "--limit",
                    str(limit),
                    "--json",
                    "number,title,body,labels,url",
                ],
                worktree,
            )
            if res.returncode == 0:
                return _parse_issue_items(json.loads(res.stdout or "[]"))
        except (OSError, json.JSONDecodeError):
            pass

        pat = self._get_pat()
        if not pat:
            return []

        remote_res = self._runner(["git", "remote", "get-url", "origin"], worktree)
        if remote_res.returncode != 0:
            return []
        owner_repo = extract_github_owner_repo(remote_res.stdout)
        if owner_repo is None:
            return []

        owner, repo = owner_repo
        url = f"https://api.github.com/repos/{owner}/{repo}/issues"
        headers = {
            "Authorization": f"Bearer {pat}",
            "Accept": "application/vnd.github+json",
        }
        params: dict[str, str | int] = {"state": "open", "labels": label, "per_page": limit}
        try:
            if self._http_client is not None:
                resp = self._http_client.get(url, headers=headers, params=params, timeout=15.0)
            else:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.get(url, headers=headers, params=params)
            if resp.status_code == 200:
                raw = [
                    it
                    for it in resp.json()
                    if isinstance(it, dict) and "pull_request" not in it
                ]
                return _parse_issue_items(raw)
        except (httpx.HTTPError, ValueError):
            return []
        return []

    def enqueue_issues_as_goals(
        self,
        session: Session,
        project: ProjectORM,
        issues: Sequence[GitHubIssue],
        *,
        target_path: str = "src",
    ) -> IssueIngestionReport:
        """Sanitize issues (blocking prompt injection) and enqueue idempotent goals."""
        enqueued: list[int] = []
        skipped: list[int] = []
        rejected: list[tuple[int, str]] = []

        for issue in issues:
            group_slug = f"issue-{issue.number}"
            existing = session.scalar(
                select(GoalORM.id).where(
                    GoalORM.project_id == project.id,
                    GoalORM.branch_group_slug == group_slug,
                )
            )
            if existing is not None:
                skipped.append(issue.number)
                continue

            combined = f"{issue.title}\n\n{issue.body}".strip()
            sanitized = sanitize_for_cloud(combined, external_untrusted=True)
            if not sanitized.allowed:
                rejected.append((issue.number, sanitized.rejection_reason or "rejected"))
                continue

            goal = GoalORM(
                project_id=project.id,
                title=f"Issue #{issue.number}: {issue.title[:200]}",
                goal_type="bugfix",
                branch_group_slug=group_slug,
                base_branch=project.default_branch,
                push_and_pr=True,
            )
            session.add(goal)
            session.flush()

            session.add(
                TaskORM(
                    goal_id=goal.id,
                    project_id=project.id,
                    task_type="bugfix",
                    target_path=target_path,
                    target_symbol=sanitized.sanitized_text[:1000],
                    state=TaskState.READY.value,
                )
            )
            enqueued.append(goal.id)

        session.flush()
        return IssueIngestionReport(
            enqueued_goal_ids=tuple(enqueued),
            skipped_existing=tuple(skipped),
            rejected_issues=tuple(rejected),
        )
