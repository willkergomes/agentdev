"""Background worker daemon consuming goals with heartbeats and per-project locks."""

from __future__ import annotations

import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.control import ControlCommandService
from agentdev.application.runner import SingleWorkerRunner
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import GoalORM, TaskORM, WorkerORM
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient

from .health import ActiveWindow, lower_process_priority


@dataclass(frozen=True)
class WorkerConfig:
    """Runtime settings for `WorkerDaemon`."""

    worker_id: str
    parallel_slots: int = 1
    cooldown_seconds: float = 20.0
    poll_interval_seconds: float = 5.0
    active_window: ActiveWindow | None = None
    low_priority: bool = True
    base_url: str = DEFAULT_LLAMA_BASE_URL
    model: str = "local-model"

    def __post_init__(self) -> None:
        if self.parallel_slots < 1:
            raise ValueError("parallel_slots must be >= 1")
        if self.cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be >= 0")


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
    ) -> None:
        self._session_factory = session_factory
        self._worktrees_root = worktrees_root
        self._config = config
        self._llm = llm_client or LlamaServerClient(base_url=config.base_url, model=config.model)
        self._pr_adapter = pr_adapter or GhCliPullRequestAdapter()
        self._python_executable = python_executable
        self._commands = ControlCommandService(session_factory)
        self._paused = False
        self._hostname = socket.gethostname()
        self._pid = os.getpid()

    def _upsert_heartbeat(self, status: str, *, llm_healthy: bool) -> None:
        now = datetime.now(UTC)
        with self._session_factory() as session:
            worker = session.get(WorkerORM, self._config.worker_id)
            if worker is None:
                worker = WorkerORM(
                    worker_id=self._config.worker_id,
                    hostname=self._hostname,
                    pid=self._pid,
                    status=status,
                    parallel_slots=self._config.parallel_slots,
                    cooldown_seconds=int(self._config.cooldown_seconds),
                    last_heartbeat_at=now,
                    llm_local_healthy=llm_healthy,
                )
                session.add(worker)
            else:
                worker.hostname = self._hostname
                worker.pid = self._pid
                worker.status = status
                worker.parallel_slots = self._config.parallel_slots
                worker.cooldown_seconds = int(self._config.cooldown_seconds)
                worker.last_heartbeat_at = now
                worker.llm_local_healthy = llm_healthy
            session.commit()

    def _select_ready_goal_ids(self) -> list[int]:
        """Select up to `parallel_slots` PLANNED goals belonging to distinct projects."""
        with self._session_factory() as session:
            stmt = (
                select(GoalORM)
                .where(GoalORM.status == "PLANNED")
                .order_by(GoalORM.created_at.asc(), GoalORM.id.asc())
            )
            goals = list(session.scalars(stmt).all())
            selected: list[int] = []
            locked_projects: set[int] = set()
            for goal in goals:
                if goal.project_id in locked_projects:
                    continue
                has_ready = session.scalar(
                    select(TaskORM.id)
                    .where(
                        TaskORM.goal_id == goal.id,
                        TaskORM.state == TaskState.READY.value,
                    )
                    .limit(1)
                )
                if has_ready is not None:
                    selected.append(goal.id)
                    locked_projects.add(goal.project_id)
                if len(selected) >= self._config.parallel_slots:
                    break
            return selected

    def _run_one_goal(self, goal_id: int, *, dry_run: bool) -> None:
        runner = SingleWorkerRunner(
            self._session_factory,
            worktrees_root=self._worktrees_root,
            llm_client=self._llm,
            pr_adapter=self._pr_adapter,
            python_executable=self._python_executable,
        )
        runner.run_goal(goal_id, dry_run=dry_run)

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
            elif item.status == "APPLIED" and item.command == "RESUME":
                self._paused = False

        llm_healthy = self._llm.check_health()

        if self._paused:
            self._upsert_heartbeat("PAUSED", llm_healthy=llm_healthy)
            return TickResult("PAUSED", len(applied), 0, skipped_reason="paused")

        if (
            self._config.active_window is not None
            and not self._config.active_window.is_within_window(now_local)
        ):
            self._upsert_heartbeat("IDLE", llm_healthy=llm_healthy)
            return TickResult("IDLE", len(applied), 0, skipped_reason="outside_active_window")

        goal_ids = self._select_ready_goal_ids()
        if not goal_ids:
            self._upsert_heartbeat("IDLE", llm_healthy=llm_healthy)
            return TickResult("IDLE", len(applied), 0, skipped_reason="no_ready_goals")

        self._upsert_heartbeat("BUSY", llm_healthy=llm_healthy)
        if len(goal_ids) == 1:
            self._run_one_goal(goal_ids[0], dry_run=dry_run)
        else:
            with ThreadPoolExecutor(max_workers=len(goal_ids)) as pool:
                futures = [
                    pool.submit(self._run_one_goal, gid, dry_run=dry_run) for gid in goal_ids
                ]
                for fut in futures:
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

        ticks = 0
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                result = self.run_single_tick()
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                delay = (
                    self._config.cooldown_seconds
                    if result.goals_executed > 0
                    else self._config.poll_interval_seconds
                )
                if stop_event is not None:
                    stop_event.wait(delay)
                else:
                    time.sleep(delay)
        finally:
            self._upsert_heartbeat("STOPPING", llm_healthy=False)
