"""Unit tests for Wave 33: semantic tier routing, SQLite GPU leases, and llm-up/llm-down."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import inspect

from agentdev.application.deferred_scheduler import apply_transient_defer_if_eligible
from agentdev.application.gpu_lease import GpuLeaseService
from agentdev.application.model_router import ModelRouter, resolve_task_profile
from agentdev.application.task_dispatch import execute_task
from agentdev.cli.main import main as cli_main
from agentdev.domain.backoff import (
    BackoffCategory,
    classify_deferrable_error,
    compute_backoff_decision,
)
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TaskState, TierLevel
from agentdev.domain.personas import (
    BUILTIN_PERSONA_PRESETS,
    _infer_profile_tier,
    get_persona_preset,
    match_profile_selector,
)
from agentdev.domain.runtime import LocalRuntimeSpec, RuntimeState, resolve_runtime_settings
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.llm.runtime_manager import RuntimeTransitionResult
from agentdev.infrastructure.toolchains import PythonToolchainAdapter
from agentdev.worker import WorkerConfig, WorkerDaemon


class _FakeRuntime:
    def __init__(self, *, ok: bool = True, state: RuntimeState = RuntimeState.READY) -> None:
        self._ok = ok
        self._state = state
        self._profile_id: str | None = None
        self.loaded: list[str] = []
        self.unloaded = 0

    def current_profile_id(self) -> str | None:
        return self._profile_id

    def state(self) -> RuntimeState:
        return self._state

    def ensure_loaded(self, profile: LlmProfileSpec) -> RuntimeTransitionResult:
        self.loaded.append(profile.profile_id)
        if not self._ok:
            return RuntimeTransitionResult(False, RuntimeState.FAILED, None, error="OOM load fail")
        self._profile_id = profile.profile_id
        self._state = RuntimeState.READY
        return RuntimeTransitionResult(True, RuntimeState.READY, profile.profile_id)

    def unload(self) -> RuntimeTransitionResult:
        self.unloaded += 1
        self._profile_id = None
        self._state = RuntimeState.STOPPED
        return RuntimeTransitionResult(True, RuntimeState.STOPPED, None)


def _sample_profiles() -> list[LlmProfileSpec]:
    return [
        LlmProfileSpec(
            profile_id="local-qwen-4b", tier=TierLevel.LOCAL, provider="llama_server",
            model="qwen-4b", priority=5, enabled=True,
        ),
        LlmProfileSpec(
            profile_id="local-text-slow", tier=TierLevel.LOCAL, provider="llama_server",
            model="slow", priority=20, enabled=True,
        ),
        LlmProfileSpec(
            profile_id="local-disabled", tier=TierLevel.LOCAL, provider="llama_server",
            model="off", priority=1, enabled=False,
        ),
        LlmProfileSpec(
            profile_id="local-mmproj", tier=TierLevel.LOCAL, provider="llama_server",
            model="vlm", priority=12, enabled=True,
            local_runtime=LocalRuntimeSpec(mmproj_path="models/mmproj.gguf"),
        ),
        LlmProfileSpec(
            profile_id="gemini-t2-lite", tier=TierLevel.CLOUD_FREE, provider="gemini",
            model="gemini-flash-lite", api_key_env="GEMINI_API_KEY", priority=10,
        ),
        LlmProfileSpec(
            profile_id="gemini-t3-pro", tier=TierLevel.FRONTIER, provider="gemini",
            model="gemini-pro", api_key_env="GEMINI_API_KEY", priority=10,
        ),
    ]


def test_semantic_tier_selectors_and_persona_presets() -> None:
    profiles = _sample_profiles()
    assert match_profile_selector("tier:local", profiles) == profiles[0]
    assert match_profile_selector("tier:local-vision", profiles) == profiles[3]
    assert match_profile_selector("tier:t2", profiles) == profiles[4]
    assert match_profile_selector("tier:t3", profiles) == profiles[5]
    assert match_profile_selector("LOCAL-QWEN-4B", profiles) == profiles[0]
    assert match_profile_selector("local-disabled", profiles) is None
    assert match_profile_selector("unknown:tier", profiles) is None

    assert _infer_profile_tier("tier:local", {}) == 1
    assert _infer_profile_tier("tier:local-vision", {}) == 1
    assert _infer_profile_tier("tier:t2", {}) == 2
    assert _infer_profile_tier("tier:t3", {}) == 3

    for role_id, preset in BUILTIN_PERSONA_PRESETS.items():
        assert "local-llama" not in preset.default_llm_chain, role_id
        assert "local-vlm" not in preset.default_llm_chain, role_id

    ops = get_persona_preset("devops")
    assert "llm-up" in ops.allowed_task_types
    assert "llm-down" in ops.allowed_task_types
    assert get_persona_preset("designer").default_llm_chain == (
        "tier:local-vision", "gemini-t2-flash",
    )


def test_gpu_lease_lifecycle_shared_exclusive_reclaim_and_force_release(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    try:
        svc = GpuLeaseService(create_session_factory(engine))
        now = datetime.now(UTC)

        # Acquire shared lease
        r1 = svc.acquire(
            profile_id="local-qwen-4b", worker_id="w1", goal_id=1,
            pid=os.getpid(), now=now,
        )
        assert r1.acquired and r1.reason == "acquired"

        # Same worker renews
        r_same = svc.acquire(
            profile_id="local-qwen-4b", worker_id="w1", goal_id=1,
            pid=os.getpid(), now=now + timedelta(seconds=10),
        )
        assert r_same.acquired and r_same.reason == "renewed"

        # Different worker + same non-exclusive profile shares resident
        r_share = svc.acquire(
            profile_id="local-qwen-4b", worker_id="w2", goal_id=2,
            pid=os.getpid(), now=now + timedelta(seconds=10),
        )
        assert r_share.acquired and r_share.reason == "shared_resident"

        # Different worker + different profile is blocked with GPU_LOCKED
        r_blk = svc.acquire(
            profile_id="local-mmproj", worker_id="w2", goal_id=2,
            pid=os.getpid(), now=now + timedelta(seconds=10),
        )
        assert not r_blk.acquired and r_blk.reason.startswith("GPU_LOCKED:")

        # Different worker requesting exclusive is blocked
        r_excl_blk = svc.acquire(
            profile_id="local-qwen-4b", worker_id="w2", goal_id=2,
            exclusive=True, pid=os.getpid(), now=now + timedelta(seconds=10),
        )
        assert not r_excl_blk.acquired and "GPU_LOCKED" in r_excl_blk.reason

        # Live local PID blocks force_release(force=False)
        ok_refuse, msg_refuse = svc.force_release("default", force=False)
        assert not ok_refuse and "alive" in msg_refuse.lower()

        # Expired lease reclaimed by another worker (r_same renewed at now+10s -> expires now+610s)
        expired_now = now + timedelta(seconds=615)
        r_reclaim = svc.acquire(
            profile_id="local-mmproj", worker_id="w2", goal_id=2,
            exclusive=True, pid=os.getpid(), now=expired_now,
        )
        assert r_reclaim.acquired and r_reclaim.reason == "reclaimed_stale"
        assert svc.renew("default", worker_id="w2", llama_pid=12345, now=expired_now) is True
        assert svc.renew("default", worker_id="w1", now=expired_now) is False

        active = svc.list_active(now=expired_now)
        assert len(active) == 1 and active[0]["llama_pid"] == 12345
        assert active[0]["exclusive"] is True

        # Dead local PID reclaimed by GC
        r_dead = svc.acquire(
            "slot-b", profile_id="local-qwen-4b", worker_id="dead-w",
            pid=999_999_999, now=expired_now,
        )
        assert r_dead.acquired
        assert svc.reclaim_stale(now=expired_now) == 1

        # Release with force=True succeeds
        ok_force, _ = svc.force_release("default", force=True)
        assert ok_force and svc.list_active(now=expired_now) == []
        assert svc.release(worker_id=None, goal_id=None) == 0
    finally:
        engine.dispose()


def test_gpu_busy_backoff_defers_task(tmp_path: Path) -> None:
    msg = "GPU_LOCKED: slot 'default' held by worker=w1 goal=1 profile=local-qwen-4b"
    assert classify_deferrable_error(msg) == BackoffCategory.GPU_BUSY
    assert classify_deferrable_error("GPU lease held by worker=w2") == BackoffCategory.GPU_BUSY
    assert classify_deferrable_error("gpu_busy") == BackoffCategory.GPU_BUSY

    now = datetime.now(UTC)
    dec = compute_backoff_decision(BackoffCategory.GPU_BUSY, defer_count=0, max_defers=4, now=now)
    assert dec.should_defer and dec.delay_seconds == 45
    dec_cap = compute_backoff_decision(
        BackoffCategory.GPU_BUSY, defer_count=9, max_defers=12, now=now
    )
    assert dec_cap.should_defer and dec_cap.delay_seconds == 600

    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectORM(slug="p", name="P", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="docstrings")
            session.add(goal)
            session.flush()
            task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="docstrings",
                target_path="a.py", state=TaskState.READY.value,
            )
            session.add(task)
            session.flush()
            deferred, info = apply_transient_defer_if_eligible(
                session, task=task, goal=goal, error_text=msg, tier=1, now=now
            )
            assert deferred and "GPU_BUSY" in info
            assert task.state == TaskState.DEFERRED.value
            assert goal.status == "DEFERRED"
    finally:
        engine.dispose()


def test_llm_up_down_dispatch_and_model_router_lease(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            repo = LlmProfileRepository(session)
            for p in _sample_profiles():
                repo.upsert(p)
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="Ops", goal_type="llm-up")
            session.add(goal)
            session.flush()
            t_up = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="llm-up",
                target_path=".", state=TaskState.READY.value, role_id="devops",
            )
            t_down = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="llm-down",
                target_path=".", state=TaskState.READY.value, role_id="devops",
            )
            t_dev = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="docstrings",
                target_path="a.py", state=TaskState.READY.value, role_id="developer",
            )
            session.add_all([t_up, t_down, t_dev])
            session.commit()

            picked = resolve_task_profile(session, t_dev, goal, project_max_tier=2)
            assert picked is not None and picked.profile_id == "local-qwen-4b"

        rt = _FakeRuntime()
        tc = PythonToolchainAdapter()
        out_up, tier_up, strat_up = execute_task(
            tc, tmp_path, t_up, LlamaServerClient(), dry_run=False,
            session_factory=factory, runtime_manager=rt, worker_id="ops-1",
        )
        assert out_up.ok and tier_up == 0 and strat_up == "llm_up"
        assert json.loads(t_up.handoff_payload_json)["profile_id"] == "local-qwen-4b"
        assert rt.loaded == ["local-qwen-4b"]

        # Another worker hitting ModelRouter for a local model receives GPU_LOCKED
        settings = resolve_runtime_settings(runtime_mode="managed", hw_preset="gpu-6gb", env={})
        router = ModelRouter(rt, settings, ledger_path=tmp_path / "quota.db", env={})
        with factory() as session:
            dec = router.acquire_client(
                session, _sample_profiles()[0], project_max_tier=1,
                goal_id=999, worker_id="other-worker",
            )
            assert not dec.ok and dec.reason.startswith("GPU_LOCKED:")

        # llm-down releases lease and unloads runtime
        out_dn, tier_dn, strat_dn = execute_task(
            tc, tmp_path, t_down, LlamaServerClient(), dry_run=False,
            session_factory=factory, runtime_manager=rt, worker_id="ops-1",
        )
        assert out_dn.ok and tier_dn == 0 and strat_dn == "llm_down"
        assert rt.unloaded == 1
        assert GpuLeaseService(factory).list_active() == []
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()


def test_worker_daemon_propagates_runtime_settings_gc_and_shutdown(
    tmp_path: Path, monkeypatch: Any
) -> None:
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        rt = _FakeRuntime()
        full_rt = resolve_runtime_settings(
            runtime_mode="managed", hw_preset="gpu-6gb", vram_mb=4800,
            vram_settle_sec=2.5, llama_bin="/opt/llama", llama_cache="/cache",
            llama_device="Vulkan0", env={},
        )
        daemon = WorkerDaemon(
            factory, worktrees_root=tmp_path / "wt", logs_dir=tmp_path / "logs",
            runtime_manager=rt, runtime_settings=full_rt,
            config=WorkerConfig(worker_id="w-ops", runtime_mode="managed", hw_preset="gpu-6gb"),
        )
        captured: list[Any] = []

        class _CaptureRunner:
            def __init__(self, *_a: Any, **kw: Any) -> None:
                captured.append(kw.get("model_router"))

            def run_goal(self, _gid: int, *, dry_run: bool = False) -> Any:
                return type("S", (), {"tasks_ok": 0, "tasks_failed": 0, "commits_count": 0})()

        monkeypatch.setattr("agentdev.worker.daemon.SingleWorkerRunner", _CaptureRunner)
        daemon._run_one_goal(1, dry_run=True)
        assert captured and captured[0] is not None
        assert captured[0]._settings is full_rt
        assert captured[0]._settings.usable_vram_mb == 4800
        assert captured[0]._settings.llama_device == "Vulkan0"
        assert captured[0]._settings.llama_cache_dir == "/cache"
        assert captured[0]._settings.llama_bin == "/opt/llama"
        assert captured[0]._settings.vram_settle_seconds == 2.5

        # Seed a stale lease and a lease owned by w-ops
        svc = GpuLeaseService(factory)
        past = datetime.now(UTC) - timedelta(seconds=1200)
        svc.acquire("stale", profile_id="p", worker_id="old", pid=os.getpid(), now=past)
        svc.acquire("default", profile_id="p", worker_id="w-ops", pid=os.getpid())
        daemon.run_forever(max_ticks=1)
        assert svc.list_active() == []
        assert rt.unloaded == 1
    finally:
        engine.dispose()


def test_cli_llm_locks_unlock_and_alembic_0014(tmp_path: Path, capsys: Any) -> None:
    home = tmp_path / "home"
    env = os.environ.copy()
    env["AGENTDEV_HOME"] = str(home)
    home.mkdir()
    repo_root = Path(__file__).resolve().parents[2]
    res = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=repo_root, env=env, capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr

    engine = init_database(home / "state.db")
    try:
        insp = inspect(engine)
        assert "llm_runtime_leases" in insp.get_table_names()
        cols = {c["name"] for c in insp.get_columns("llm_runtime_leases")}
        assert {
            "slot", "profile_id", "goal_id", "worker_id", "hostname",
            "pid", "llama_pid", "exclusive", "acquired_at", "lease_expires_at",
        }.issubset(cols)

        svc = GpuLeaseService(create_session_factory(engine))
        assert cli_main(["llm", "locks", "--home", str(home)]) == 0
        assert "no active" in capsys.readouterr().out.lower()

        svc.acquire(profile_id="local-qwen-4b", worker_id="w1", goal_id=7, pid=os.getpid())
        assert cli_main(["llm", "locks", "--home", str(home)]) == 0
        out = capsys.readouterr().out
        assert "local-qwen-4b" in out and "worker=w1" in out

        assert cli_main(["llm", "unlock", "--slot", "default", "--home", str(home)]) == 1
        assert "alive" in capsys.readouterr().out.lower()

        assert cli_main(["llm", "unlock", "--slot", "default", "--force", "--home", str(home)]) == 0
        assert "Released" in capsys.readouterr().out
        assert svc.list_active() == []
    finally:
        engine.dispose()
