"""Unit tests for Wave 26.3: capability fallback, explicit router logging, and vision errors."""

from __future__ import annotations

import subprocess
from pathlib import Path

import httpx
import pytest

from agentdev.application.model_router import (
    ModelRouter,
    resolve_attempt_llm_client,
    resolve_task_profile,
)
from agentdev.application.runner import SingleWorkerRunner
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TaskState, TierLevel
from agentdev.domain.runtime import RuntimeState, resolve_runtime_settings
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult
from agentdev.infrastructure.llm.runtime_manager import ExternalLlamaAdapter
from agentdev.infrastructure.llm.vision_client import invoke_vision_chat
from agentdev.infrastructure.logging_store import ExecutionLogger
from agentdev.worker import WorkerConfig, WorkerDaemon


class _StubLogger(ExecutionLogger):
    def __init__(self) -> None:
        super().__init__(None, console=False)
        self.task_logs: list[tuple[int, str, str]] = []
        self.worker_logs: list[tuple[str, str, str]] = []

    def log_task(
        self,
        task_id: int,
        message: str,
        *,
        worker_id: str | None = None,
        level: str = "INFO",
    ) -> None:
        del worker_id
        self.task_logs.append((task_id, level, message))

    def log_worker(self, worker_id: str, message: str, *, level: str = "INFO") -> None:
        self.worker_logs.append((worker_id, level, message))


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "CI"],
        ["git", "config", "user.email", "ci@example.com"],
    ):
        subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True)
    (repo / "mod.py").write_text("def hello() -> str:\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


def test_resolve_task_profile_capability_fallback_and_tier_bounds(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            repo.upsert(
                LlmProfileSpec(
                    profile_id="disabled-vlm",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="disabled-vl",
                    requires_vision=True,
                    enabled=False,
                    priority=1,
                )
            )
            repo.upsert(
                LlmProfileSpec(
                    profile_id="custom-text-t1",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-text",
                    requires_vision=False,
                    priority=5,
                )
            )
            repo.upsert(
                LlmProfileSpec(
                    profile_id="custom-vlm-t2",
                    tier=TierLevel.CLOUD_FREE,
                    provider="gemini",
                    model="gemini-vision-custom",
                    api_key_env="GEMINI_API_KEY",
                    requires_vision=True,
                    priority=20,
                )
            )
            repo.upsert(
                LlmProfileSpec(
                    profile_id="custom-pro-t3",
                    tier=TierLevel.FRONTIER,
                    provider="gemini",
                    model="gemini-pro-custom",
                    api_key_env="GEMINI_API_KEY",
                    requires_vision=True,
                    priority=1,
                )
            )
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="UI", goal_type="ui-audit")
            session.add(goal)
            session.flush()
            t_audit = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="ui-audit",
                target_path="/",
                state=TaskState.READY.value,
            )
            t_docs = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docs-draft",
                target_path="README.md",
                state=TaskState.READY.value,
            )
            session.add_all([t_audit, t_docs])
            session.commit()

            # designer default_llm_chain=("tier:local-vision", "gemini-t2-flash") has no match.
            # ui-audit prioritizes requires_vision=True despite Tier 2 > Tier 1.
            picked_audit = resolve_task_profile(
                session, t_audit, goal, worker_role_id="designer", project_max_tier=3
            )
            assert picked_audit is not None and picked_audit.profile_id == "custom-vlm-t2"

            # Non-ui-audit sorts by (False, tier, priority) -> Tier 1 text wins over Tier 2/3.
            picked_docs = resolve_task_profile(
                session, t_docs, goal, worker_role_id="designer", project_max_tier=3
            )
            assert picked_docs is not None and picked_docs.profile_id == "custom-text-t1"

            # Persona max_tier is respected: doc_specialist has max_tier=1,
            # so even with project_max_tier=3 it never selects Tier 2 or Tier 3.
            t_docs.role_id = "doc_specialist"
            picked_doc_spec = resolve_task_profile(
                session, t_docs, goal, project_max_tier=3
            )
            assert picked_doc_spec is not None and picked_doc_spec.profile_id == "custom-text-t1"

            # Project ceiling blocks Tier 2 when designer needs T2 fallback and T1 is removed.
            t_audit_blocked = resolve_task_profile(
                session, t_audit, goal, worker_role_id="cto", project_max_tier=2
            )
            assert t_audit_blocked is not None and t_audit_blocked.profile_id == "custom-vlm-t2"
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()


def test_resolve_attempt_llm_client_messages_and_runner_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    LlmProfileCache.invalidate()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    home = tmp_path / "home"
    home.mkdir()
    engine = init_database(home / "state.db")

    monkeypatch.setattr(
        LlamaServerClient,
        "chat",
        lambda self, *_a, **_kw: LlmInvocationResult(
            ok=True,
            text='"""Return greeting."""',
            model=self.model,
            input_tokens=5,
            output_tokens=5,
        ),
    )

    try:
        factory = create_session_factory(engine)
        settings = resolve_runtime_settings(hw_preset="gpu-6gb", env={})
        router = ModelRouter(
            ExternalLlamaAdapter(health_fn=lambda _u: 200),
            settings,
            ledger_path=home / "ledger.db",
            env={"GEMINI_API_KEY": "secret-val"},
        )

        with factory() as session:
            p_repo = LlmProfileRepository(session)
            p_repo.upsert(
                LlmProfileSpec(
                    profile_id="local-ok",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-7b",
                    base_url="http://127.0.0.1:8080/v1",
                    vram_estimate_mb=4_000,
                )
            )
            p_repo.upsert(
                LlmProfileSpec(
                    profile_id="local-oom",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-72b",
                    vram_estimate_mb=9_500,
                )
            )
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(repo), max_tier_allowed=1)
            session.add(proj)
            session.flush()
            goal = GoalORM(
                project_id=proj.id, title="Run", goal_type="docstrings", base_branch="main"
            )
            session.add(goal)
            session.flush()

            t_nomatch = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="docstrings",
                target_path="mod.py", state=TaskState.READY.value,
            )
            t_rejected = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="docstrings",
                target_path="mod.py", affinity_profile_id="local-oom", state=TaskState.READY.value,
            )
            t_ok = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="docstrings",
                target_path="mod.py", affinity_profile_id="local-ok", state=TaskState.READY.value,
            )
            t_ctx = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="context",
                target_path=".", state=TaskState.READY.value,
            )
            session.add_all([t_nomatch, t_rejected, t_ok, t_ctx])
            session.commit()

            # 1) profile is None
            c1, r1, m1 = resolve_attempt_llm_client(
                router, session, task=t_nomatch, goal=goal,
                project_max_tier=1, worker_role_id="auto",
            )
            assert (c1, r1) == (None, None)
            assert m1 == (
                "ModelRouter: no enabled profile matched role=- within max_tier=1; "
                "using default local client."
            )

            # 2) rejected (VRAM > budget and max_tier=1 blocks cloud fallback)
            c2, r2, m2 = resolve_attempt_llm_client(
                router, session, task=t_rejected, goal=goal, project_max_tier=1,
            )
            assert (c2, r2) == (None, None)
            assert m2 is not None and m2.startswith("ModelRouter rejected (local-oom):")
            assert m2.endswith("; using default local client.")

            # 3) direct local success
            c3, r3, m3 = resolve_attempt_llm_client(
                router, session, task=t_ok, goal=goal, project_max_tier=1,
            )
            assert c3 is not None and r3 == 1
            assert m3 == (
                f"ModelRouter -> profile=local-ok T1 state={RuntimeState.EXTERNAL.value} "
                "(local_ready)"
            )

            # 4) fallback_used=True when Tier 2 cloud is available
            p_repo.upsert(
                LlmProfileSpec(
                    profile_id="gemini-t2",
                    tier=TierLevel.CLOUD_FREE,
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    api_key_env="GEMINI_API_KEY",
                )
            )
            session.commit()
            c4, r4, m4 = resolve_attempt_llm_client(
                router, session, task=t_rejected, goal=goal, project_max_tier=2,
            )
            try:
                assert c4 is not None and r4 == 2
                assert m4 is not None and m4.startswith(
                    "ModelRouter fallback to gemini-3.5-flash-lite (T2):"
                )
            finally:
                if hasattr(c4, "close"):
                    c4.close()  # type: ignore[union-attr]

            gid = goal.id
            id_nomatch, id_rejected, id_ok, id_ctx = t_nomatch.id, t_rejected.id, t_ok.id, t_ctx.id

        stub_logger = _StubLogger()
        runner = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            llm_client=LlamaServerClient(
                base_url="http://127.0.0.1:8080/v1", model="fallback-local"
            ),
            logger=stub_logger,
            model_router=router,
        )
        summary = runner.run_goal(gid, dry_run=True)
        assert summary.tasks_ok == 4

        by_task: dict[int, list[tuple[str, str]]] = {}
        for tid, lvl, msg in stub_logger.task_logs:
            by_task.setdefault(tid, []).append((lvl, msg))

        assert any(
            lvl == "WARNING" and "no enabled profile matched" in msg
            for lvl, msg in by_task[id_nomatch]
        )
        assert any(
            lvl == "WARNING" and "ModelRouter rejected (local-oom):" in msg
            for lvl, msg in by_task[id_rejected]
        )
        assert any(
            lvl == "INFO" and "ModelRouter -> profile=local-ok T1" in msg
            for lvl, msg in by_task[id_ok]
        )
        assert any(
            lvl == "INFO" and "LLM target: model=qwen-7b url=http://127.0.0.1:8080/v1" in msg
            for lvl, msg in by_task[id_ok]
        )
        assert not any("LLM target:" in msg for _, msg in by_task[id_ctx])
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()


def test_vision_client_error_context_and_daemon_startup_log(tmp_path: Path) -> None:
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")

    def _http_err(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Backend loading model")

    with httpx.Client(transport=httpx.MockTransport(_http_err)) as client:
        res_http = invoke_vision_chat(
            base_url="http://127.0.0.1:8080/v1",
            model="qwen-vl-4b",
            system_prompt="Sys",
            user_prompt="User",
            image_paths=[shot],
            http_client=client,
        )
    assert not res_http.ok
    assert res_http.error == (
        "Vision HTTP 503 (model=qwen-vl-4b, url=http://127.0.0.1:8080/v1/chat/completions): "
        "Backend loading model"
    )

    def _raise_err(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with httpx.Client(transport=httpx.MockTransport(_raise_err)) as client:
        res_exc = invoke_vision_chat(
            base_url="http://127.0.0.1:8090/v1",
            model="local-vlm",
            system_prompt="Sys",
            user_prompt="User",
            image_paths=[shot],
            http_client=client,
        )
    assert not res_exc.ok
    assert res_exc.error is not None
    assert (
        "Vision LLM error (model=local-vlm, url=http://127.0.0.1:8090/v1/chat/completions):"
        in res_exc.error
    )
    assert "connection refused" in res_exc.error

    engine = init_database(tmp_path / "daemon.db")
    try:
        logs_dir = tmp_path / "logs"
        daemon = WorkerDaemon(
            create_session_factory(engine),
            worktrees_root=tmp_path / "wts",
            config=WorkerConfig(
                worker_id="dev-vega",
                runtime_mode="managed",
                hw_preset="gpu-6gb",
                low_priority=False,
                poll_interval_seconds=0.0,
            ),
            logs_dir=logs_dir,
        )
        daemon.run_forever(max_ticks=1)
        log_text = (logs_dir / "worker-dev-vega.log").read_text(encoding="utf-8")
        assert "Worker started (" in log_text
        assert "runtime_mode=managed, hw_preset=gpu-6gb" in log_text
    finally:
        engine.dispose()
