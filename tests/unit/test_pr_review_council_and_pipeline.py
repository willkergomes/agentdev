"""Unit tests for Wave 26: PR Review Council, idempotent PR comments & factory pipelines."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from agentdev.application.pr_review_council import (
    PrReviewCouncilService,
    enqueue_factory_pipeline,
)
from agentdev.application.task_dispatch import execute_task
from agentdev.cli.main import main
from agentdev.domain.factory_pipeline import (
    FACTORY_PIPELINE_PRESETS,
    build_council_pr_comment_marker,
    evaluate_pr_review_verdict,
    list_factory_pipeline_presets,
)
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GitDeliveryORM, TaskORM
from agentdev.infrastructure.db.models_council import CouncilMessageORM, CouncilSessionORM
from agentdev.infrastructure.db.repositories import GoalRepository, ProjectRepository
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import PythonToolchainAdapter


def test_domain_verdict_marker_presets_and_personas() -> None:
    ok_v = evaluate_pr_review_verdict(qa_passed=True, arch_passed=True, visual_passed=True)
    assert ok_v.approved is True
    assert ok_v.status == "APPROVE_PR"
    assert ok_v.blocking_roles == ()

    bad_v = evaluate_pr_review_verdict(qa_passed=False, arch_passed=True, visual_passed=False)
    assert bad_v.approved is False
    assert bad_v.status == "REQUEST_CHANGES"
    assert bad_v.blocking_roles == ("designer", "qa")

    marker = build_council_pr_comment_marker(12, 1)
    assert marker == "<!-- agentdev-council:delivery=12:cycle=1 -->"
    assert list_factory_pipeline_presets() == ("ui-to-pr", "code-to-pr", "full-ui-to-pr")
    assert FACTORY_PIPELINE_PRESETS["ui-to-pr"] == ("ui-audit", "qa-verify", "pr-council")
    assert FACTORY_PIPELINE_PRESETS["code-to-pr"] == ("bugfix", "qa-verify", "pr-council")
    assert "pr-council" in get_persona_preset("cto").allowed_task_types
    assert "pr-council" in get_persona_preset("ceo").allowed_task_types


def test_post_pr_comment_gh_create_and_duplicate_skip(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    marker = build_council_pr_comment_marker(7, 0)

    def runner_create(args: object, _cwd: Path) -> subprocess.CompletedProcess[str]:
        cmd = [str(x) for x in args]  # type: ignore[attr-defined]
        calls.append(cmd)
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"url": "https://github.com/o/r/pull/1", "comments": []})
            )
        if cmd[:3] == ["gh", "pr", "comment"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="https://github.com/o/r/pull/1#issuecomment-10\n"
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="")

    adapter = GhCliPullRequestAdapter(runner=runner_create)
    res_new = adapter.post_pr_comment(
        tmp_path, branch="agentdev/feat", body=f"{marker}\nHello", marker=marker
    )
    assert res_new.ok is True
    assert res_new.mode == "gh-created"
    assert res_new.url == "https://github.com/o/r/pull/1#issuecomment-10"
    assert any(c[:3] == ["gh", "pr", "comment"] for c in calls)

    calls.clear()

    def runner_dup(args: object, _cwd: Path) -> subprocess.CompletedProcess[str]:
        cmd = [str(x) for x in args]  # type: ignore[attr-defined]
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({
                "url": "https://github.com/o/r/pull/1",
                "comments": [{"body": f"{marker}\nOld comment"}],
            }),
        )

    res_dup = GhCliPullRequestAdapter(runner=runner_dup).post_pr_comment(
        tmp_path, branch="agentdev/feat", body=f"{marker}\nHello", marker=marker
    )
    assert res_dup.ok is True
    assert res_dup.mode == "gh-skipped-dup"
    assert not any(c[:3] == ["gh", "pr", "comment"] for c in calls)


def test_post_pr_comment_rest_create_patch_and_offline_skip(tmp_path: Path) -> None:
    marker = build_council_pr_comment_marker(9, 1)

    def no_gh_runner(args: object, _cwd: Path) -> subprocess.CompletedProcess[str]:
        cmd = [str(x) for x in args]  # type: ignore[attr-defined]
        if cmd[:3] == ["git", "remote", "get-url"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/acme/demo.git\n")
        raise FileNotFoundError("gh missing")

    res_offline = GhCliPullRequestAdapter(env={}, runner=no_gh_runner).post_pr_comment(
        tmp_path, branch="feat/x", body="hi", marker=marker
    )
    assert res_offline.ok is False
    assert res_offline.mode == "skipped"

    seen_requests: list[tuple[str, str]] = []
    comments_state: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, str(request.url)))
        path = request.url.path
        if request.method == "GET" and path.endswith("/pulls"):
            return httpx.Response(200, json=[{"number": 42, "html_url": "https://github.com/acme/demo/pull/42"}])
        if request.method == "GET" and path.endswith("/issues/42/comments"):
            return httpx.Response(200, json=list(comments_state))
        if request.method == "POST" and path.endswith("/issues/42/comments"):
            comments_state.append({"id": 777, "body": f"{marker}\ncreated"})
            return httpx.Response(201, json={"html_url": "https://github.com/acme/demo/pull/42#issuecomment-777"})
        if request.method == "PATCH" and path.endswith("/issues/comments/777"):
            return httpx.Response(200, json={"html_url": "https://github.com/acme/demo/pull/42#issuecomment-777"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GhCliPullRequestAdapter(
        env={"AGENTDEV_GITHUB_PAT": "tok"},
        runner=no_gh_runner,
        http_client=client,
    )
    res_post = adapter.post_pr_comment(
        tmp_path, branch="feat/x", body=f"{marker}\n1", marker=marker
    )
    assert res_post.ok is True
    assert res_post.mode == "rest-created"

    res_patch = adapter.post_pr_comment(
        tmp_path, branch="feat/x", body=f"{marker}\n2", marker=marker
    )
    assert res_patch.ok is True
    assert res_patch.mode == "rest-updated"
    assert ("PATCH", "https://api.github.com/repos/acme/demo/issues/comments/777") in seen_requests


def test_pr_review_council_approve_and_request_changes_loopback(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    engine = init_database(db_path)
    factory = create_session_factory(engine)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    posted_bodies: list[str] = []

    def gh_runner(args: object, _cwd: Path) -> subprocess.CompletedProcess[str]:
        cmd = [str(x) for x in args]  # type: ignore[attr-defined]
        if cmd[:3] == ["gh", "pr", "view"]:
            payload = {"url": "https://github.com/acme/demo/pull/5", "comments": []}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload))
        if cmd[:3] == ["gh", "pr", "comment"]:
            posted_bodies.append(cmd[-1])
            return subprocess.CompletedProcess(
                cmd, 0, stdout="https://github.com/acme/demo/pull/5#issuecomment-1"
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="")

    try:
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="demo", name="Demo", local_path=str(repo_dir)
            )
            g_ok = GoalRepository(session).create(
                project_id=proj.id, title="Approve goal", goal_type="code-to-pr",
                branch_group_slug="ok-branch", base_branch="main",
            )
            g_ok.max_review_cycles = 2
            session.add_all([
                TaskORM(
                    goal_id=g_ok.id, project_id=proj.id, task_type="qa-verify", target_path=".",
                    state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps(
                        {"qa_passed": True, "summary": "All gates green"}
                    ),
                ),
                TaskORM(
                    goal_id=g_ok.id, project_id=proj.id, task_type="pr-diff-audit", target_path=".",
                    state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps(
                        {"audit_passed": True, "summary": "Clean diff"}
                    ),
                ),
            ])
            d_ok = GitDeliveryORM(
                project_id=proj.id, goal_id=g_ok.id, worktree_path=str(repo_dir),
                branch_name="agentdev/ok", base_branch="main", status="PR_OPEN",
                pr_url="https://github.com/acme/demo/pull/5",
            )
            session.add(d_ok)

            g_bad = GoalRepository(session).create(
                project_id=proj.id, title="Reject goal", goal_type="ui-to-pr",
                branch_group_slug="bad-branch", base_branch="main",
            )
            g_bad.max_review_cycles = 2
            session.add_all([
                TaskORM(
                    goal_id=g_bad.id, project_id=proj.id, task_type="ui-audit", target_path="/",
                    state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps(
                        {"defects": [{"severity": "CRITICAL", "title": "Overflow"}]}
                    ),
                ),
                TaskORM(
                    goal_id=g_bad.id, project_id=proj.id, task_type="qa-verify", target_path=".",
                    state=TaskState.FAILED.value, review_cycle=0,
                    handoff_payload_json=json.dumps(
                        {
                            "qa_passed": False,
                            "failure_target_path": "app.py",
                            "summary": "pytest failed",
                        }
                    ),
                ),
            ])
            d_bad = GitDeliveryORM(
                project_id=proj.id, goal_id=g_bad.id, worktree_path=str(repo_dir),
                branch_name="agentdev/bad", base_branch="main", status="PR_OPEN",
            )
            session.add(d_bad)
            session.commit()
            d_ok_id, d_bad_id, g_bad_id = d_ok.id, d_bad.id, g_bad.id

        svc = PrReviewCouncilService(factory, pr_adapter=GhCliPullRequestAdapter(runner=gh_runner))
        res_ok = svc.run_for_delivery(d_ok_id)
        assert res_ok.verdict == "APPROVE_PR"
        assert res_ok.delivery_status == "APPROVED_READY_FOR_MERGE"
        assert res_ok.comment_mode == "gh-created"
        assert res_ok.loopback_task_ids == ()
        assert len(posted_bodies) == 1
        assert build_council_pr_comment_marker(d_ok_id, 0) in posted_bodies[0]

        with factory() as session:
            sess = session.get(CouncilSessionORM, res_ok.council_session_id)
            assert sess is not None and sess.status == "CONSENSUS"
            msgs = session.query(CouncilMessageORM).filter_by(session_id=sess.id).all()
            assert [m.persona_role for m in msgs] == ["designer", "architect", "qa", "cto"]

        res_bad = svc.run_for_delivery(d_bad_id)
        assert res_bad.verdict == "REQUEST_CHANGES"
        assert res_bad.delivery_status == "CHANGES_REQUESTED"
        assert len(res_bad.loopback_task_ids) == 2

        with factory() as session:
            fix_t = session.get(TaskORM, res_bad.loopback_task_ids[0])
            qa_t = session.get(TaskORM, res_bad.loopback_task_ids[1])
            assert fix_t is not None and fix_t.task_type == "bugfix"
            assert fix_t.state == TaskState.READY.value
            assert fix_t.target_path == "app.py" and fix_t.review_cycle == 1
            assert qa_t is not None and qa_t.task_type == "qa-verify"
            assert qa_t.state == TaskState.WAITING_DEPS.value
            # Verify max_review_cycles blocks additional loopbacks when cycle >= max_review_cycles
            qa_t.review_cycle = 2
            session.commit()

        res_capped = svc.run_for_goal(g_bad_id, delivery_id=d_bad_id, post_comment=False)
        assert res_capped.verdict == "REQUEST_CHANGES"
        assert res_capped.loopback_task_ids == ()
    finally:
        engine.dispose()


def test_enqueue_pipeline_dispatch_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "agentdev-home"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "demo", "--path", str(repo_dir), "--home", str(home)]) == 0
    capsys.readouterr()

    assert main([
        "pr", "pipeline", "demo", "--preset", "ui-to-pr", "--target", "http://127.0.0.1:8501",
        "--push-and-pr", "--max-cycles", "3", "--home", str(home),
    ]) == 0
    out_pipe = capsys.readouterr().out
    assert "Enqueued factory pipeline 'ui-to-pr'" in out_pipe

    engine = init_database(home / "state.db")
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            proj = ProjectRepository(session).get_by_slug("demo")
            assert proj is not None
            with pytest.raises(ValueError, match="Unknown pipeline preset"):
                enqueue_factory_pipeline(session, proj, preset="bad-preset", target=".")
            g2_id, t2_ids = enqueue_factory_pipeline(
                session, proj, preset="code-to-pr", target="src/mod.py", push_and_pr=False
            )
            delivery = GitDeliveryORM(
                project_id=proj.id, goal_id=g2_id, worktree_path=str(repo_dir),
                branch_name="agentdev/code-to-pr", base_branch="main", status="ACTIVE_WORKTREE",
            )
            session.add(delivery)
            session.commit()
            d_id = delivery.id

            tasks = session.query(TaskORM).filter_by(goal_id=g2_id).order_by(TaskORM.id.asc()).all()
            assert [t.task_type for t in tasks] == ["bugfix", "qa-verify", "pr-council"]
            assert [t.state for t in tasks] == [
                TaskState.READY.value, TaskState.WAITING_DEPS.value, TaskState.WAITING_DEPS.value
            ]
            assert [t.role_id for t in tasks] == ["developer", "qa", "cto"]
            assert json.loads(tasks[1].depends_on_json) == [tasks[0].id]
            assert json.loads(tasks[2].depends_on_json) == [tasks[1].id]
            assert len(t2_ids) == 3

            # Dispatch without session_factory returns clean failure
            tc = PythonToolchainAdapter()
            llm = LlamaServerClient()
            no_sf_out, _, strat = execute_task(tc, repo_dir, tasks[2], llm, dry_run=True)
            assert no_sf_out.ok is False and strat == "pr_review_council"

            # Dispatch with session_factory executes PR Review Council
            tasks[1].state = TaskState.SUCCEEDED.value
            tasks[1].handoff_payload_json = json.dumps({"qa_passed": True})
            session.commit()
            ok_out, _, _ = execute_task(
                tc, repo_dir, tasks[2], llm, dry_run=True, session_factory=factory
            )
            assert ok_out.ok is True and "APPROVE_PR" in ok_out.detail

        rc_rev = main(
            ["pr", "review", str(d_id), "--no-comment", "--dry-run", "--home", str(home)]
        )
        assert rc_rev == 0
        out_rev = capsys.readouterr().out
        assert "verdict=APPROVE_PR" in out_rev
        assert "status=APPROVED_READY_FOR_MERGE" in out_rev
    finally:
        engine.dispose()
