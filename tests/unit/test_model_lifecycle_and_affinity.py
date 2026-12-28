"""Unit tests for Wave 18B: hardware presets, affinity scheduler, runtime manager, and 0008."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from sqlalchemy import inspect, select

from agentdev.application.model_router import (
    ModelRouter,
    resolve_task_profile,
    select_next_ready_task_with_affinity,
    select_ready_goal_ids_with_affinity,
)
from agentdev.application.runner import SingleWorkerRunner
from agentdev.cli.main import main as cli_main
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TaskState, TierLevel
from agentdev.domain.runtime import (
    DEFAULT_HARDWARE_PRESET,
    LocalRuntimeSpec,
    RuntimeMode,
    RuntimeState,
    get_hardware_preset,
    list_hardware_preset_ids,
    resolve_runtime_settings,
)
from agentdev.domain.scheduling import (
    AffinityCandidate,
    order_by_model_affinity,
    score_task_affinity,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import (
    AttemptORM,
    GoalORM,
    LlmCallORM,
    ProjectORM,
    TaskORM,
    WorkerORM,
)
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult, ServerLiveTelemetry
from agentdev.infrastructure.llm.provider_factory import GatewayLlmAdapter
from agentdev.infrastructure.llm.runtime_manager import (
    ExternalLlamaAdapter,
    LlamaRouterAdapter,
    SubprocessLlamaLifecycleManager,
    build_llama_server_args,
)
from agentdev.infrastructure.skills import SkillLoader
from agentdev.ui.telemetry import load_sidebar_llm_telemetry
from agentdev.worker import WorkerConfig, WorkerDaemon


def test_hardware_presets_and_precedence() -> None:
    ids = list_hardware_preset_ids()
    assert DEFAULT_HARDWARE_PRESET == "gpu-6gb"
    assert "gpu-6gb" in ids
    assert "gpu-6gb-vulkan" not in ids
    assert "workstation-48gb" in ids
    assert "cpu-only" in ids

    preset = get_hardware_preset("gpu-6gb")
    assert preset.usable_vram_mb == 5_600
    assert preset.vram_settle_seconds == 1.5

    env = {
        "AGENTDEV_RUNTIME_MODE": "router",
        "AGENTDEV_HW_PRESET": "gpu-12gb",
        "AGENTDEV_VRAM_MB": "10000",
        "AGENTDEV_MAX_BATCH_PER_MODEL": "6",
    }
    from_env = resolve_runtime_settings(env=env)
    assert from_env.runtime_mode == RuntimeMode.ROUTER
    assert from_env.hw_preset_id == "gpu-12gb"
    assert from_env.usable_vram_mb == 10_000
    assert from_env.max_batch_per_model == 6

    cli_wins = resolve_runtime_settings(
        runtime_mode="managed",
        hw_preset="gpu-8gb",
        vram_mb=7_000,
        vram_settle_sec=0.5,
        llama_bin="/opt/llama-server",
        max_batch=4,
        starvation_min=15,
        env=env,
    )
    assert cli_wins.runtime_mode == RuntimeMode.MANAGED
    assert cli_wins.hw_preset_id == "gpu-8gb"
    assert cli_wins.usable_vram_mb == 7_000
    assert cli_wins.vram_settle_seconds == 0.5
    assert cli_wins.llama_bin == "/opt/llama-server"
    assert cli_wins.max_batch_per_model == 4
    assert cli_wins.starvation_minutes == 15

    with pytest.raises(ValueError, match="Unknown hardware preset"):
        get_hardware_preset("nonexistent-gpu")


def test_affinity_scoring_batching_and_anti_starvation() -> None:
    t0 = AffinityCandidate(1, 1, 0, None, 100, 1.0)
    resident = AffinityCandidate(2, 2, 1, "vlm-local", 100, 2.0)
    other = AffinityCandidate(3, 3, 1, "coder-local", 100, 2.0)
    cloud = AffinityCandidate(4, 4, 2, "gemini-t2-lite", 100, 1.0)
    aged = AffinityCandidate(5, 5, 1, "coder-local", 100, 45.0)

    assert score_task_affinity(
        t0, resident_profile_id="vlm-local", batch_size_for_profile=0
    ) > score_task_affinity(
        resident, resident_profile_id="vlm-local", batch_size_for_profile=1
    )

    ordered = order_by_model_affinity(
        [other, cloud, resident, t0, aged],
        resident_profile_id="vlm-local",
        max_batch=10,
        starvation_minutes=30,
    )
    assert [c.item_id for c in ordered] == [1, 2, 4, 5, 3]

    # When max_batch is reached for the resident model, allow switching to other models.
    rotated = order_by_model_affinity(
        [resident, other],
        resident_profile_id="vlm-local",
        consecutive_same_profile=10,
        max_batch=10,
        starvation_minutes=30,
    )
    assert rotated[0].item_id == 3


def test_build_llama_server_args_and_external_adapter() -> None:
    profile = LlmProfileSpec(
        profile_id="vlm-local",
        tier=TierLevel.LOCAL,
        provider="llama_server",
        model="qwen-vl",
        base_url="http://127.0.0.1:8090/v1",
        context_window=8_192,
        requires_vision=True,
        vram_estimate_mb=4_800,
        local_runtime=LocalRuntimeSpec(
            model_path="models/qwen-vl.gguf",
            mmproj_path="models/mmproj.gguf",
            draft_model_path="models/draft.gguf",
            flash_attn=True,
            extra_args=("--jinja",),
        ),
    )
    preset = get_hardware_preset("gpu-6gb")
    args = build_llama_server_args(profile, preset, llama_bin="llama-server")
    assert "--port" in args and "8090" in args
    assert "-m" in args and "models/qwen-vl.gguf" in args
    assert "--mmproj" in args and "models/mmproj.gguf" in args
    assert "-md" in args and "models/draft.gguf" in args
    assert "-fa" in args and "--jinja" in args

    ext = ExternalLlamaAdapter(health_fn=lambda _url: 200)
    ok = ext.ensure_loaded(profile)
    assert ok.ok and ok.state == RuntimeState.EXTERNAL
    assert ext.unload().ok


class _FakeProc:
    def __init__(self, pid: int = 12345, exit_code: int | None = None) -> None:
        self.pid = pid
        self._exit_code = exit_code
        self.terminated = False

    def poll(self) -> int | None:
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True
        self._exit_code = 0

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self._exit_code = 0
        return 0


def test_subprocess_lifecycle_manager_swap_and_oom(tmp_path: Path) -> None:
    sleeps: list[float] = []
    health_seq = iter([503, 200, 200])
    procs: list[_FakeProc] = []

    def fake_popen(cmd: list[str], **_kwargs: Any) -> _FakeProc:
        del cmd
        p = _FakeProc(pid=1000 + len(procs))
        procs.append(p)
        return p

    settings = resolve_runtime_settings(runtime_mode="managed", hw_preset="gpu-6gb", env={})
    mgr = SubprocessLlamaLifecycleManager(
        tmp_path / "runtime",
        settings,
        popen_fn=fake_popen,
        health_fn=lambda _url: next(health_seq, 200),
        sleep_fn=sleeps.append,
        poll_interval_seconds=0.1,
    )
    p1 = LlmProfileSpec(
        profile_id="coder", tier=TierLevel.LOCAL, provider="llama_server", model="qwen-coder"
    )
    p2 = LlmProfileSpec(
        profile_id="vlm", tier=TierLevel.LOCAL, provider="llama_server", model="qwen-vl"
    )

    r1 = mgr.ensure_loaded(p1)
    assert r1.ok and r1.state == RuntimeState.READY
    assert RuntimeState.STARTING in r1.transitions
    assert RuntimeState.WARMING_UP in r1.transitions

    # Swap terminates p1 and waits settle delay.
    r2 = mgr.ensure_loaded(p2)
    assert r2.ok and procs[0].terminated
    assert 1.5 in sleeps
    assert RuntimeState.SETTLING in r2.transitions

    assert mgr.unload().ok and mgr.state() == RuntimeState.STOPPED

    # OOM stderr detection.
    def oom_popen(_cmd: list[str], **kwargs: Any) -> _FakeProc:
        kwargs["stderr"].write("VK_ERROR_OUT_OF_DEVICE_MEMORY: failed to allocate")
        kwargs["stderr"].flush()
        return _FakeProc(pid=9999, exit_code=1)

    mgr_oom = SubprocessLlamaLifecycleManager(
        tmp_path / "runtime_oom",
        settings,
        popen_fn=oom_popen,
        health_fn=lambda _url: 503,
        sleep_fn=lambda _s: None,
    )
    r_oom = mgr_oom.ensure_loaded(p1)
    assert not r_oom.ok and r_oom.oom_detected


def test_llama_router_adapter_load_and_swap() -> None:
    calls: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.path == "/models":
            return httpx.Response(200, json={"data": [{"id": "m1"}]})
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = LlamaRouterAdapter("http://127.0.0.1:8080/v1", http_client=client)
    assert adapter.list_loaded_models() == ["m1"]

    p1 = LlmProfileSpec(
        profile_id="p1", tier=TierLevel.LOCAL, provider="llama_server", model="m1"
    )
    p2 = LlmProfileSpec(
        profile_id="p2", tier=TierLevel.LOCAL, provider="llama_server", model="m2"
    )
    assert adapter.ensure_loaded(p1).ok
    assert adapter.ensure_loaded(p2).ok
    assert ("POST", "/models/unload") in calls
    assert ("POST", "/models/load") in calls


def test_model_router_cloud_fallback_and_db_selection(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    engine = init_database(db_path)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            repo = LlmProfileRepository(session)
            repo.upsert(
                LlmProfileSpec(
                    profile_id="gemini-t2-lite",
                    tier=TierLevel.CLOUD_FREE,
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    api_key_env="GEMINI_API_KEY",
                    context_window=1_000_000,
                )
            )
            proj1 = ProjectORM(slug="p1", name="P1", local_path=str(tmp_path))
            proj2 = ProjectORM(slug="p2", name="P2", local_path=str(tmp_path))
            session.add_all([proj1, proj2])
            session.flush()
            g1 = GoalORM(
                project_id=proj1.id,
                title="G1",
                goal_type="docstrings",
                affinity_profile_id="other",
            )
            g2 = GoalORM(
                project_id=proj2.id,
                title="G2",
                goal_type="docstrings",
                affinity_profile_id="vlm-local",
            )
            session.add_all([g1, g2])
            session.flush()
            session.add_all(
                [
                    TaskORM(
                        goal_id=g1.id,
                        project_id=proj1.id,
                        task_type="docstrings",
                        target_path="a.py",
                        state=TaskState.READY.value,
                        current_tier=1,
                    ),
                    TaskORM(
                        goal_id=g2.id,
                        project_id=proj2.id,
                        task_type="docstrings",
                        target_path="b.py",
                        state=TaskState.READY.value,
                        current_tier=1,
                    ),
                ]
            )
            session.commit()

            selected = select_ready_goal_ids_with_affinity(
                session,
                parallel_slots=1,
                resident_profile_id="vlm-local",
            )
            assert selected == [g2.id]

            settings = resolve_runtime_settings(hw_preset="gpu-6gb", env={})
            router = ModelRouter(
                ExternalLlamaAdapter(health_fn=lambda _u: 200),
                settings,
                ledger_path=tmp_path / "quota.db",
                env={"GEMINI_API_KEY": "fake-key"},
            )
            too_big = LlmProfileSpec(
                profile_id="big-local",
                tier=TierLevel.LOCAL,
                provider="llama_server",
                model="big-model",
                vram_estimate_mb=9_000,
            )
            dec = router.acquire_client(session, too_big, project_max_tier=2)
            assert dec.ok and dec.fallback_used and dec.tier == TierLevel.CLOUD_FREE
            if dec.client is not None and hasattr(dec.client, "close"):
                dec.client.close()

            blocked = router.acquire_client(session, too_big, project_max_tier=1)
            assert not blocked.ok and not blocked.fallback_used
    finally:
        engine.dispose()


def test_cli_hw_presets_and_runtime_status(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["llm", "hw-presets"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "gpu-6gb (default)" in out
    assert "workstation-48gb" in out

    rc2 = cli_main(["llm", "runtime", "status", "--hw-preset", "gpu-12gb"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "preset=gpu-12gb" in out2
    assert "state=EXTERNAL" in out2


def test_alembic_0008_roundtrip_via_subprocess(tmp_path: Path) -> None:
    db_path = tmp_path / "mig0008.db"
    env = os.environ.copy()
    env["AGENTDEV_HOME"] = str(tmp_path)
    repo_root = Path(__file__).resolve().parents[2]
    res = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    # Verify via SQLAlchemy inspector on the upgraded DB file.
    target = tmp_path / "state.db"
    if not target.is_file():
        target = db_path
        engine = init_database(target)
    else:
        engine = init_database(target)
    try:
        insp = inspect(engine)
        worker_cols = {c["name"] for c in insp.get_columns("workers")}
        llm_cols = {c["name"] for c in insp.get_columns("llm_profiles")}
        task_cols = {c["name"] for c in insp.get_columns("tasks")}
        assert "active_model_profile_id" in worker_cols
        assert "runtime_state" in worker_cols
        assert "vram_estimate_mb" in llm_cols
        assert "requires_vision" in llm_cols
        assert "affinity_profile_id" in task_cols
    finally:
        engine.dispose()


def test_select_next_ready_task_with_affinity_and_resolve_profile(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "affinity_tasks.db")
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            repo.upsert(
                LlmProfileSpec(
                    profile_id="vlm-local",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-vl",
                    requires_vision=True,
                    vram_estimate_mb=4_200,
                )
            )
            repo.upsert(
                LlmProfileSpec(
                    profile_id="coder-local",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-coder",
                    vram_estimate_mb=3_800,
                )
            )
            proj = ProjectORM(slug="p", name="P", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(
                project_id=proj.id,
                title="Affinity Goal",
                goal_type="docstrings",
                affinity_profile_id="coder-local",
            )
            session.add(goal)
            session.flush()
            t_coder = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docstrings",
                target_path="a.py",
                state=TaskState.READY.value,
                current_tier=1,
                priority=10,
            )
            t_vlm = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docstrings",
                target_path="b.py",
                state=TaskState.READY.value,
                current_tier=1,
                priority=10,
                affinity_profile_id="vlm-local",
            )
            session.add_all([t_coder, t_vlm])
            session.commit()

            p_coder = resolve_task_profile(session, t_coder, goal)
            p_vlm = resolve_task_profile(session, t_vlm, goal)
            assert p_coder is not None and p_coder.profile_id == "coder-local"
            assert p_vlm is not None and p_vlm.profile_id == "vlm-local"

            picked = select_next_ready_task_with_affinity(
                session,
                goal.id,
                resident_profile_id="vlm-local",
                consecutive_same_profile=0,
                max_batch=2,
            )
            assert picked is not None and picked.id == t_vlm.id

            rotated = select_next_ready_task_with_affinity(
                session,
                goal.id,
                resident_profile_id="vlm-local",
                consecutive_same_profile=2,
                max_batch=2,
            )
            assert rotated is not None and rotated.id == t_coder.id
    finally:
        engine.dispose()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "Test"],
        ["git", "config", "user.email", "test@agentdev.local"],
    ):
        subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True)
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("def alpha() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("def beta() -> int:\n    return 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


def test_runner_with_model_router_local_and_cloud_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    LlmProfileCache.invalidate()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    home = tmp_path / "agentdev_home"
    home.mkdir()
    engine = init_database(home / "state.db")
    factory = create_session_factory(engine)
    close_calls: list[str] = []

    orig_close = GatewayLlmAdapter.close

    def _spy_close(self: GatewayLlmAdapter) -> None:
        close_calls.append(self.model)
        orig_close(self)

    monkeypatch.setattr(GatewayLlmAdapter, "close", _spy_close)
    monkeypatch.setattr(
        LlamaServerClient,
        "chat",
        lambda self, *_args, **_kwargs: LlmInvocationResult(
            ok=True,
            text='"""Return integer constant."""',
            model=self.model,
            input_tokens=40,
            output_tokens=10,
        ),
    )

    try:
        with factory() as session:
            p_repo = LlmProfileRepository(session)
            p_repo.upsert(
                LlmProfileSpec(
                    profile_id="local-ok",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-coder-7b",
                    vram_estimate_mb=4_000,
                )
            )
            p_repo.upsert(
                LlmProfileSpec(
                    profile_id="local-oom",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-72b",
                    vram_estimate_mb=9_000,
                )
            )
            p_repo.upsert(
                LlmProfileSpec(
                    profile_id="gemini-t2",
                    tier=TierLevel.CLOUD_FREE,
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    api_key_env="GEMINI_API_KEY",
                    context_window=1_000_000,
                )
            )
            proj = ProjectORM(
                slug="demo",
                name="Demo",
                local_path=str(repo),
                max_tier_allowed=2,
            )
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="Docstrings", goal_type="docstrings")
            session.add(goal)
            session.flush()
            t1 = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docstrings",
                target_path="src/a.py",
                state=TaskState.READY.value,
                current_tier=1,
                priority=10,
                affinity_profile_id="local-ok",
            )
            t2 = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docstrings",
                target_path="src/b.py",
                state=TaskState.READY.value,
                current_tier=1,
                priority=20,
                affinity_profile_id="local-oom",
            )
            session.add_all([t1, t2])
            session.commit()
            goal_id = goal.id

        # Patch TieredModelGateway.invoke so Tier 2 fallback succeeds offline cleanly.
        from agentdev.infrastructure.llm.gateway import GatewayCallResult, TieredModelGateway

        monkeypatch.setattr(
            TieredModelGateway,
            "invoke",
            lambda self, **_kw: GatewayCallResult(
                ok=True,
                tier=TierLevel.CLOUD_FREE,
                profile_id="gemini-t2",
                model="gemini-3.5-flash-lite",
                text='"""Return beta value."""',
                input_tokens=50,
                output_tokens=12,
                latency_ms=25,
                actual_cost_micro_usd=0,
                redactions_count=0,
            ),
        )

        settings = resolve_runtime_settings(hw_preset="gpu-6gb", env={})
        router = ModelRouter(
            ExternalLlamaAdapter(health_fn=lambda _u: 200),
            settings,
            ledger_path=home / "quota_ledger.db",
            env={"GEMINI_API_KEY": "fake-key"},
        )
        runner = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            model_router=router,
            max_batch_per_model=10,
            starvation_minutes=30,
        )
        summary = runner.run_goal(goal_id)
        assert summary.tasks_ok == 2
        assert summary.tasks_failed == 0
        assert close_calls == ["gemini-3.5-flash-lite"]

        with factory() as session:
            attempts = list(session.scalars(select(AttemptORM).order_by(AttemptORM.id.asc())).all())
            assert [a.tier for a in attempts] == [1, 2]
            calls = list(session.scalars(select(LlmCallORM).order_by(LlmCallORM.id.asc())).all())
            assert [c.tier for c in calls] == [1, 2]

        # Smoke test WorkerDaemon._run_one_goal constructing ModelRouter when runtime_manager set.
        daemon = WorkerDaemon(
            factory,
            worktrees_root=home / "worktrees",
            config=WorkerConfig(worker_id="dev-test", hw_preset="gpu-6gb"),
            runtime_manager=ExternalLlamaAdapter(health_fn=lambda _u: 200),
        )
        daemon._run_one_goal(goal_id, dry_run=True)
    finally:
        engine.dispose()


def test_load_sidebar_llm_telemetry_runtime_vram_and_swaps(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "telemetry_18c.db")
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            repo.upsert(
                LlmProfileSpec(
                    profile_id="vlm-local",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-vl",
                    vram_estimate_mb=4_200,
                    requires_vision=True,
                )
            )
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="docstrings")
            session.add(goal)
            session.flush()
            task = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docstrings",
                target_path="a.py",
                state=TaskState.READY.value,
            )
            session.add(task)
            session.flush()
            att = AttemptORM(
                task_id=task.id,
                attempt_no=1,
                tier=1,
                edit_strategy="ast_docstring",
                outcome="PASS",
            )
            session.add(att)
            session.flush()

            now = datetime.now(UTC)
            session.add_all(
                [
                    WorkerORM(
                        worker_id="dev-old",
                        hostname="host",
                        pid=101,
                        status="STOPPED",
                        active_model_profile_id="other",
                        runtime_state="STOPPED",
                        last_heartbeat_at=now - timedelta(minutes=5),
                    ),
                    WorkerORM(
                        worker_id="dev-vega",
                        hostname="host",
                        pid=102,
                        status="BUSY",
                        active_model_profile_id="vlm-local",
                        runtime_state="READY",
                        last_heartbeat_at=now,
                    ),
                ]
            )
            session.add_all(
                [
                    LlmCallORM(
                        attempt_id=att.id,
                        project_id=proj.id,
                        tier=1,
                        provider="llama-server",
                        model="qwen-vl",
                    ),
                    LlmCallORM(
                        attempt_id=att.id,
                        project_id=proj.id,
                        tier=1,
                        provider="llama-server",
                        model="qwen-vl",
                    ),
                    LlmCallORM(
                        attempt_id=att.id,
                        project_id=proj.id,
                        tier=1,
                        provider="llama-server",
                        model="qwen-vl",
                    ),
                    LlmCallORM(
                        attempt_id=att.id,
                        project_id=proj.id,
                        tier=2,
                        provider="tier2",
                        model="gemini-3.5-flash-lite",
                    ),
                    LlmCallORM(
                        attempt_id=att.id,
                        project_id=proj.id,
                        tier=1,
                        provider="llama-server",
                        model="qwen-coder",
                    ),
                    LlmCallORM(
                        attempt_id=att.id,
                        project_id=proj.id,
                        tier=1,
                        provider="llama-server",
                        model="qwen-coder",
                    ),
                ]
            )
            session.commit()

            mock_llm = MagicMock(spec=LlamaServerClient)
            mock_llm.model = "qwen-vl"
            mock_llm.get_live_telemetry.return_value = ServerLiveTelemetry(online=True, n_ctx=8192)
            tel = load_sidebar_llm_telemetry(
                session,
                llm_client=mock_llm,
                env={"AGENTDEV_HW_PRESET": "gpu-8gb"},
            )
            assert tel.runtime_state == "READY"
            assert tel.resident_profile_id == "vlm-local"
            assert tel.hw_preset_id == "gpu-8gb"
            assert tel.vram_used_mb == 4_200
            assert tel.vram_budget_mb == 7_200
            assert tel.swaps_avoided == 3
    finally:
        engine.dispose()


def test_llama_cache_precedence_path_resolution_and_subprocess_env(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_both = {
        "AGENTDEV_LLAMA_CACHE": str(tmp_path / "agentdev_cache"),
        "LLAMA_CACHE": str(tmp_path / "llama_cache"),
    }
    assert resolve_runtime_settings(env={}).llama_cache_dir == ""
    assert (
        resolve_runtime_settings(env={"LLAMA_CACHE": env_both["LLAMA_CACHE"]}).llama_cache_dir
        == env_both["LLAMA_CACHE"]
    )
    assert (
        resolve_runtime_settings(env=env_both).llama_cache_dir
        == env_both["AGENTDEV_LLAMA_CACHE"]
    )
    cli_cache = str(tmp_path / "cli_cache")
    assert (
        resolve_runtime_settings(llama_cache=cli_cache, env=env_both).llama_cache_dir == cli_cache
    )

    abs_draft = str((tmp_path / "abs-draft.gguf").resolve())
    profile = LlmProfileSpec(
        profile_id="vlm-rel",
        tier=TierLevel.LOCAL,
        provider="llama_server",
        model="qwen-vl",
        local_runtime=LocalRuntimeSpec(
            model_path="qwen-vl.gguf",
            mmproj_path="mmproj.gguf",
            draft_model_path=abs_draft,
        ),
    )
    args = build_llama_server_args(
        profile,
        get_hardware_preset("gpu-6gb"),
        llama_cache_dir=cli_cache,
    )
    assert args[args.index("-m") + 1] == str(Path(cli_cache) / "qwen-vl.gguf")
    assert args[args.index("--mmproj") + 1] == str(Path(cli_cache) / "mmproj.gguf")
    assert args[args.index("-md") + 1] == abs_draft

    captured_kwargs: list[dict[str, Any]] = []

    def fake_popen(_cmd: list[str], **kwargs: Any) -> _FakeProc:
        captured_kwargs.append(kwargs)
        return _FakeProc(pid=4321)

    settings = resolve_runtime_settings(
        runtime_mode="managed",
        hw_preset="gpu-6gb",
        llama_cache=cli_cache,
        env={},
    )
    mgr = SubprocessLlamaLifecycleManager(
        tmp_path / "rt_cache",
        settings,
        popen_fn=fake_popen,
        health_fn=lambda _u: 200,
        sleep_fn=lambda _s: None,
    )
    assert mgr.ensure_loaded(profile).ok
    assert captured_kwargs[0]["env"]["LLAMA_CACHE"] == cli_cache

    rc = cli_main(["llm", "runtime", "status", "--llama-cache", cli_cache])
    assert rc == 0
    assert f"cache={cli_cache}" in capsys.readouterr().out


def test_agentdev_project_skills_metadata_parsed_cleanly() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    loader = SkillLoader()
    guard = loader.resolve("project:agentdev-clean-arch-guard", project_root=repo_root)
    ui_audit = loader.resolve("project:agentdev-streamlit-ui-audit", project_root=repo_root)

    assert guard is not None
    assert guard.source == "project"
    assert guard.requires_vision is False
    assert guard.min_context_tokens == 0
    assert guard.temperature == pytest.approx(0.1)

    assert ui_audit is not None
    assert ui_audit.source == "project"
    assert ui_audit.requires_vision is True
    assert ui_audit.min_context_tokens == 8_192
    assert ui_audit.temperature == pytest.approx(0.2)
    assert ui_audit.recommended_max_tier == 2
