"""Background worker daemon consuming goals with heartbeats, logs, and per-project locks."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.control import ControlCommandService
from agentdev.application.delivery import DeliveryLifecycleService
from agentdev.application.env_lifecycle import EnvLifecycleService
from agentdev.application.gpu_lease import GpuLeaseService, shutdown_worker_runtime
from agentdev.application.model_router import ModelRouter, select_ready_goal_ids_with_affinity
from agentdev.application.playbook_report import execute_playbook_control_command
from agentdev.application.runner import SingleWorkerRunner
from agentdev.domain.models import TaskState
from agentdev.domain.ports import LocalModelRuntimePort
from agentdev.domain.runtime import (
    DEFAULT_HARDWARE_PRESET,
    ResolvedRuntimeSettings,
    RuntimeMode,
    RuntimeState,
    resolve_runtime_settings,
)
from agentdev.infrastructure.db.engine import is_sqlite_lock_error, run_with_sqlite_retry
from agentdev.infrastructure.db.models import ControlCommandORM, TaskORM, WorkerORM
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.infrastructure.logging_store import ExecutionLogger, normalize_log_level

from .health import ActiveWindow, lower_process_priority


@dataclass(frozen=True)
class WorkerConfig:
    """Runtime settings for `WorkerDaemon`."""

    worker_id: str
    role_id: str | None = None
    persona_slug: str | None = None
    parallel_slots: int = 1
    cooldown_seconds: float = 20.0
    poll_interval_seconds: float = 5.0
    pr_poll_interval_seconds: float = 60.0
    active_window: ActiveWindow | None = None
    low_priority: bool = True
    base_url: str = DEFAULT_LLAMA_BASE_URL
    model: str = "local-model"
    console_log: bool = False
    log_level: str = "INFO"
    runtime_mode: str = RuntimeMode.EXTERNAL.value
    hw_preset: str = DEFAULT_HARDWARE_PRESET
    max_batch_per_model: int = 10
    starvation_minutes: int = 30

    def __post_init__(self) -> None:
        if self.parallel_slots < 1:
            raise ValueError("parallel_slots must be >= 1")
        if self.cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be >= 0")
        object.__setattr__(self, "log_level", normalize_log_level(self.log_level))


@dataclass(frozen=True)
class TickResult:
    """Result summary emitted by a single `WorkerDaemon.run_single_tick()` call."""

    worker_status: str
    commands_applied: int
    goals_executed: int
    skipped_reason: str | None = None


class WorkerDaemon:
    """Independent execution daemon communicating with UI/CLI solely via SQLite WAL."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        worktrees_root: Path,
        config: WorkerConfig,
        llm_client: LlamaServerClient | None = None,
        pr_adapter: GhCliPullRequestAdapter | None = None,
        python_executable: str | None = None,
        logs_dir: Path | None = None,
        runtime_manager: LocalModelRuntimePort | None = None,
        runtime_settings: ResolvedRuntimeSettings | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._worktrees_root, self._config = worktrees_root, config
        self._llm = llm_client or LlamaServerClient(base_url=config.base_url, model=config.model)
        self._pr_adapter, self._python_executable = pr_adapter or GhCliPullRequestAdapter(), python_executable  # noqa: E501
        self._logs_dir, self._runtime = logs_dir, runtime_manager
        self._runtime_settings = runtime_settings
        self._logger = (
            ExecutionLogger(logs_dir, console=config.console_log, log_level=config.log_level)
            if (logs_dir is not None or config.console_log)
            else None
        )
        self._commands = ControlCommandService(session_factory)
        self._paused = False
        self._stop_requested = False
        self._last_pr_check_mono: float = 0.0
        self._hostname = socket.gethostname()
        self._pid = os.getpid()

    @property
    def config(self) -> WorkerConfig:
        """Return current worker configuration."""
        return self._config

    def _log(self, message: str, *, level: str = "INFO") -> None:
        if self._logger is not None:
            self._logger.log_worker(self._config.worker_id, message, level=level)

    def _upsert_heartbeat(self, status: str, *, llm_healthy: bool) -> None:
        now = datetime.now(UTC)
        rt_state = (
            self._runtime.state().value
            if self._runtime is not None
            else RuntimeState.EXTERNAL.value
        )
        active_profile = self._runtime.current_profile_id() if self._runtime is not None else None

        def _write() -> None:
            with self._session_factory() as session:
                worker = session.get(WorkerORM, self._config.worker_id)
                if worker is None:
                    worker = WorkerORM(worker_id=self._config.worker_id)
                    session.add(worker)
                worker.hostname, worker.pid, worker.status = self._hostname, self._pid, status
                worker.role_id, worker.persona_slug = self._config.role_id, self._config.persona_slug  # noqa: E501
                worker.active_model_profile_id, worker.runtime_state = active_profile, rt_state
                worker.parallel_slots, worker.cooldown_seconds = self._config.parallel_slots, int(self._config.cooldown_seconds)  # noqa: E501
                worker.last_heartbeat_at, worker.llm_local_healthy = now, llm_healthy
                session.commit()

        run_with_sqlite_retry(_write)

    def _load_cmd_payload(self, command_id: int) -> dict[str, Any] | None:
        with self._session_factory() as session:
            row = session.get(ControlCommandORM, command_id)
            if row is None:
                return None
            try:
                payload = json.loads(row.payload_json or "{}")
            except json.JSONDecodeError:
                return None
            return payload if isinstance(payload, dict) else None

    def _apply_config_update(self, command_id: int) -> None:
        payload = self._load_cmd_payload(command_id)
        if payload is None:
            return
        new_parallel = self._config.parallel_slots
        new_cooldown = self._config.cooldown_seconds
        if isinstance(payload.get("parallel_slots"), int) and payload["parallel_slots"] >= 1:
            new_parallel = int(payload["parallel_slots"])
        raw_cd = payload.get("cooldown_seconds")
        if isinstance(raw_cd, (int, float)) and raw_cd >= 0:
            new_cooldown = float(raw_cd)
        self._config = replace(
            self._config, parallel_slots=new_parallel, cooldown_seconds=new_cooldown,
        )
        self._log(f"Updated config: parallel_slots={new_parallel}, cooldown_seconds={new_cooldown}")

    def _apply_role_update(self, command_id: int) -> None:
        payload = self._load_cmd_payload(command_id)
        if payload is None:
            return
        new_role = payload.get("role_id")
        if not isinstance(new_role, str) or not new_role.strip():
            return
        raw_persona = payload.get("persona_slug")
        persona_slug = (
            raw_persona.strip()
            if isinstance(raw_persona, str) and raw_persona.strip()
            else None
        )
        self._config = replace(
            self._config,
            role_id=new_role.strip().lower(),
            persona_slug=persona_slug,
        )
        self._log(
            f"Updated role: role_id={self._config.role_id}, "
            f"persona_slug={self._config.persona_slug}"
        )

    def recover_orphaned_tasks(self) -> int:
        """Reset transient tasks left behind by stopped/dead workers back to `READY`."""
        transient_states = (
            TaskState.CLAIMED.value,
            TaskState.TIER0_DETERMINISTIC.value,
            TaskState.EXECUTING_LLM.value,
            TaskState.VERIFYING.value,
            TaskState.REFLECTING.value,
            TaskState.SPLITTING.value,
        )

        def _recover() -> int:
            with self._session_factory() as session:
                alive_task_ids = {
                    w.active_task_id
                    for w in session.scalars(
                        select(WorkerORM).where(WorkerORM.status == "BUSY")
                    ).all()
                    if w.active_task_id is not None and w.worker_id != self._config.worker_id
                }
                orphans = list(
                    session.scalars(
                        select(TaskORM).where(TaskORM.state.in_(transient_states))
                    ).all()
                )
                recovered = 0
                for task in orphans:
                    if task.id in alive_task_ids:
                        continue
                    task.state = TaskState.READY.value
                    task.blocked_reason = None
                    recovered += 1
                if recovered > 0:
                    session.commit()
                return recovered

        count = run_with_sqlite_retry(_recover)
        if count > 0:
            self._log(f"Recovered {count} orphaned task(s) back to READY.", level="WARNING")
        return count

    def _select_ready_goal_ids(self) -> list[int]:
        """Select up to `parallel_slots` active goals ordered by model affinity."""
        resident = self._runtime.current_profile_id() if self._runtime is not None else None
        with self._session_factory() as session:
            return select_ready_goal_ids_with_affinity(
                session, parallel_slots=self._config.parallel_slots,
                resident_profile_id=resident, max_batch=self._config.max_batch_per_model,
                starvation_minutes=self._config.starvation_minutes,
                worker_role_id=self._config.role_id,
            )

    def _run_one_goal(self, goal_id: int, *, dry_run: bool) -> None:
        self._log(f"Running goal #{goal_id}")
        model_router: ModelRouter | None = None
        if self._runtime is not None:
            rt_settings = self._runtime_settings or resolve_runtime_settings(
                runtime_mode=self._config.runtime_mode, hw_preset=self._config.hw_preset,
                max_batch=self._config.max_batch_per_model, starvation_min=self._config.starvation_minutes,  # noqa: E501
            )
            model_router = ModelRouter(self._runtime, rt_settings, ledger_path=self._worktrees_root.parent / "quota_ledger.db")  # noqa: E501
        runner = SingleWorkerRunner(
            self._session_factory,
            worktrees_root=self._worktrees_root,
            llm_client=self._llm,
            pr_adapter=self._pr_adapter,
            python_executable=self._python_executable,
            logs_dir=self._logs_dir,
            logger=self._logger,
            worker_id=self._config.worker_id,
            cooldown_seconds=self._config.cooldown_seconds,
            model_router=model_router,
            max_batch_per_model=self._config.max_batch_per_model,
            starvation_minutes=self._config.starvation_minutes,
            role_id=self._config.role_id,
        )
        summary = runner.run_goal(goal_id, dry_run=dry_run)
        self._log(
            f"Finished goal #{goal_id}: ok={summary.tasks_ok} "
            f"failed={summary.tasks_failed} commits={summary.commits_count}"
        )

    def run_single_tick(
        self,
        *,
        now_local: datetime | None = None,
        dry_run: bool = False,
    ) -> TickResult:
        """Consume IPC commands, update heartbeat, and run eligible goals."""
        applied = self._commands.consume_pending(self._config.worker_id)
        for item in applied:
            if item.status == "APPLIED" and item.command == "PAUSE":
                self._paused = True
                self._log("Received PAUSE command.")
            elif item.status == "APPLIED" and item.command == "RESUME":
                self._paused = False
                self._log("Received RESUME command.")
            elif item.status == "APPLIED" and item.command == "STOP":
                self._stop_requested = True
                self._log("Received STOP command.")
            elif item.status == "APPLIED" and item.command == "UPDATE_CONFIG":
                self._apply_config_update(item.command_id)
            elif item.status == "APPLIED" and item.command == "SET_ROLE":
                self._apply_role_update(item.command_id)
            elif item.status == "APPLIED" and item.command == "RUN_PLAYBOOK":
                pb_id = execute_playbook_control_command(
                    self._session_factory,
                    item.command_id,
                    logs_dir=self._logs_dir,
                    global_skills_dir=self._logs_dir.parent / "skills" if self._logs_dir else None,
                )
                self._log(f"Executed RUN_PLAYBOOK command #{item.command_id} -> run #{pb_id}")

        if self._stop_requested:
            self._upsert_heartbeat("STOPPING", llm_healthy=False)
            return TickResult("STOPPING", len(applied), 0, skipped_reason="stop_requested")

        llm_healthy = self._llm.check_health()

        now_mono = time.monotonic()
        due_pr = (
            self._last_pr_check_mono == 0.0
            or (now_mono - self._last_pr_check_mono) >= self._config.pr_poll_interval_seconds
        )
        if not dry_run and due_pr:
            self._last_pr_check_mono = now_mono
            try:
                pr_svc = DeliveryLifecycleService(
                    self._session_factory, worktrees_root=self._worktrees_root,
                    pr_adapter=self._pr_adapter, logs_dir=self._logs_dir,
                )
                for res in pr_svc.reconcile_open_prs(auto_cleanup=True):
                    if res.cleaned or res.status in ("MERGED", "CLOSED"):
                        self._log(f"PR reconcile #{res.delivery_id}: {res.detail}")
            except Exception as exc:
                self._log(f"PR reconciliation skipped: {exc}", level="WARNING")
            try:
                env_svc = EnvLifecycleService(self._session_factory, runtime_root=self._worktrees_root.parent)  # noqa: E501
                for er in env_svc.cleanup_orphaned_envs():
                    self._log(f"Env GC #{er.env_id}: {er.detail}")
                reclaimed = GpuLeaseService(self._session_factory).reclaim_stale()
                if reclaimed:
                    self._log(f"GPU lease GC reclaimed {reclaimed} stale lease(s).")
            except Exception as exc:
                self._log(f"Env/GPU GC skipped: {exc}", level="WARNING")

        if self._paused:
            self._upsert_heartbeat("PAUSED", llm_healthy=llm_healthy)
            self._log(
                f"Tick completed: status=PAUSED skipped=paused llm_healthy={llm_healthy}",
                level="DEBUG",
            )
            return TickResult("PAUSED", len(applied), 0, skipped_reason="paused")

        win = self._config.active_window
        if win is not None and not win.is_within_window(now_local):
            self._upsert_heartbeat("IDLE", llm_healthy=llm_healthy)
            self._log(
                "Tick completed: status=IDLE skipped=outside_active_window "
                f"llm_healthy={llm_healthy}",
                level="DEBUG",
            )
            return TickResult("IDLE", len(applied), 0, skipped_reason="outside_active_window")

        goal_ids = self._select_ready_goal_ids()
        if not goal_ids:
            self._upsert_heartbeat("IDLE", llm_healthy=llm_healthy)
            self._log(
                f"Tick completed: status=IDLE skipped=no_ready_goals llm_healthy={llm_healthy}",
                level="DEBUG",
            )
            return TickResult("IDLE", len(applied), 0, skipped_reason="no_ready_goals")

        self._upsert_heartbeat("BUSY", llm_healthy=llm_healthy)
        if len(goal_ids) == 1:
            self._run_one_goal(goal_ids[0], dry_run=dry_run)
        else:
            with ThreadPoolExecutor(max_workers=len(goal_ids)) as pool:
                futs = [pool.submit(self._run_one_goal, gid, dry_run=dry_run) for gid in goal_ids]
                for fut in futs:
                    fut.result()

        self._upsert_heartbeat("IDLE", llm_healthy=llm_healthy)
        return TickResult("IDLE", len(applied), len(goal_ids))

    def run_forever(
        self,
        stop_event: threading.Event | None = None,
        *,
        max_ticks: int | None = None,
    ) -> None:
        """Run the polling loop until `stop_event` is set or `max_ticks` is reached."""
        if self._config.low_priority:
            lower_process_priority()
        self._log(
            f"Worker started (parallel={self._config.parallel_slots}, "
            f"cooldown={self._config.cooldown_seconds}s, "
            f"runtime_mode={self._config.runtime_mode}, hw_preset={self._config.hw_preset}, "
            f"console_log={self._config.console_log}, log_level={self._config.log_level})"
        )
        try:
            self.recover_orphaned_tasks()
        except OperationalError as exc:
            self._log(f"Could not recover orphaned tasks on startup: {exc}", level="WARNING")
        ticks = 0
        try:
            while True:
                if self._stop_requested or (stop_event is not None and stop_event.is_set()):
                    break
                try:
                    result = self.run_single_tick()
                    if self._stop_requested:
                        break
                    delay = (
                        self._config.cooldown_seconds
                        if result.goals_executed > 0
                        else self._config.poll_interval_seconds
                    )
                except OperationalError as exc:
                    if not is_sqlite_lock_error(exc):
                        raise
                    self._log(f"Transient SQLite lock on tick: {exc}; retrying next tick.", level="WARNING")  # noqa: E501
                    delay = self._config.poll_interval_seconds
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                if stop_event is not None:
                    stop_event.wait(delay)
                else:
                    time.sleep(delay)
        except KeyboardInterrupt:
            self._log("Worker interrupted (Ctrl+C).")
        finally:
            try:
                shutdown_worker_runtime(self._session_factory, self._config.worker_id, self._runtime)  # noqa: E501
            except Exception as exc:
                self._log(f"Shutdown GPU cleanup skipped: {exc}", level="WARNING")
            self._log("Worker stopped.")
            try:
                self._upsert_heartbeat("STOPPED", llm_healthy=False)
            except OperationalError as exc:
                self._log(f"Could not persist STOPPED heartbeat: {exc}", level="WARNING")
