"""Declarative IPC control command service backed by SQLite WAL."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import ControlCommandORM, GoalORM, TaskORM


@dataclass(frozen=True)
class AppliedCommand:
    """Outcome of consuming a single `control_commands` entry."""

    command_id: int
    command: str
    status: str
    detail: str


class ControlCommandService:
    """Writes and consumes declarative commands decoupling UI/CLI from worker daemons."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def enqueue(
        self,
        command: str,
        *,
        payload: Mapping[str, Any] | None = None,
        target_worker_id: str | None = None,
    ) -> int:
        """Persist a new PENDING control command and return its ID."""
        clean_cmd = command.strip().upper()
        with self._session_factory() as session:
            row = ControlCommandORM(
                target_worker_id=target_worker_id,
                command=clean_cmd,
                payload_json=json.dumps(dict(payload or {}), ensure_ascii=False),
                status="PENDING",
            )
            session.add(row)
            session.commit()
            return row.id

    def consume_pending(self, worker_id: str) -> list[AppliedCommand]:
        """Consume all PENDING commands targeting `worker_id` or global (`NULL`)."""
        results: list[AppliedCommand] = []
        now = datetime.now(UTC)

        with self._session_factory() as session:
            stmt = (
                select(ControlCommandORM)
                .where(
                    ControlCommandORM.status == "PENDING",
                    or_(
                        ControlCommandORM.target_worker_id.is_(None),
                        ControlCommandORM.target_worker_id == worker_id,
                    ),
                )
                .order_by(ControlCommandORM.created_at.asc(), ControlCommandORM.id.asc())
            )
            rows = list(session.scalars(stmt).all())
            for row in rows:
                status, detail = self._apply_row(session, row, now)
                row.status = status
                row.applied_at = now
                results.append(
                    AppliedCommand(
                        command_id=row.id,
                        command=row.command,
                        status=status,
                        detail=detail,
                    )
                )
            session.commit()
        return results

    def _apply_row(
        self,
        session: Session,
        row: ControlCommandORM,
        now: datetime,
    ) -> tuple[str, str]:
        try:
            payload = json.loads(row.payload_json or "{}")
            if not isinstance(payload, dict):
                payload = {}
        except json.JSONDecodeError:
            return "REJECTED", "Invalid JSON payload."

        cmd = row.command.strip().upper()
        if cmd in ("PAUSE", "RESUME", "UPDATE_CONFIG", "STOP"):
            return "APPLIED", f"Signal {cmd} acknowledged."

        if cmd == "SET_ROLE":
            role_id = payload.get("role_id")
            if not isinstance(role_id, str) or not role_id.strip():
                return "REJECTED", "Expected non-empty string role_id."
            return "APPLIED", f"Assigned role '{role_id.strip().lower()}'."

        if cmd == "RUN_PLAYBOOK":
            preset = payload.get("preset")
            definition = payload.get("definition")
            if not (
                (isinstance(preset, str) and preset.strip())
                or isinstance(definition, dict)
            ):
                return "REJECTED", "Expected non-empty 'preset' or 'definition' dict."
            return "APPLIED", "Queued Playbook simulation command."

        if cmd == "APPROVE_TIER_ESCALATION":
            task_id = payload.get("task_id")
            target_tier = payload.get("target_tier")
            if not isinstance(task_id, int) or not isinstance(target_tier, int):
                return "REJECTED", "Expected integer task_id and target_tier."
            task = session.get(TaskORM, task_id)
            if task is None or task.state != TaskState.BLOCKED_HUMAN.value:
                return "REJECTED", f"Task #{task_id} is not in BLOCKED_HUMAN state."
            task.state = TaskState.READY.value
            task.current_tier = target_tier
            task.blocked_reason = None
            return "APPLIED", f"Approved escalation for task #{task_id} to tier {target_tier}."

        if cmd == "RETRY_TASK":
            task_id = payload.get("task_id")
            if not isinstance(task_id, int):
                return "REJECTED", "Expected integer task_id."
            task = session.get(TaskORM, task_id)
            if task is None or task.state not in (
                TaskState.FAILED.value,
                TaskState.BLOCKED_HUMAN.value,
            ):
                return "REJECTED", f"Task #{task_id} cannot be retried from current state."
            task.state = TaskState.READY.value
            task.blocked_reason = None
            return "APPLIED", f"Queued task #{task_id} for retry."

        if cmd == "CANCEL_GOAL":
            goal_id = payload.get("goal_id")
            if not isinstance(goal_id, int):
                return "REJECTED", "Expected integer goal_id."
            goal = session.get(GoalORM, goal_id)
            if goal is None:
                return "REJECTED", f"Goal #{goal_id} not found."
            goal.status = "CANCELLED"
            goal.finished_at = now
            tasks = list(
                session.scalars(select(TaskORM).where(TaskORM.goal_id == goal_id)).all()
            )
            for task in tasks:
                if task.state == TaskState.READY.value:
                    task.state = TaskState.FAILED.value
                    task.blocked_reason = "Cancelled by operator"
                    task.finished_at = now
            return "APPLIED", f"Cancelled goal #{goal_id}."

        return "REJECTED", f"Unknown command: {cmd}"
