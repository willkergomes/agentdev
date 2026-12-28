"""SQLAlchemy repositories for projects, goals, and tasks."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.domain.visual_audit import ProjectRuntimeEnv

from .models import GoalORM, ProjectORM, TaskORM


class ProjectRepository:
    """Persistence operations for registered repositories."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self,
        slug: str,
        name: str,
        local_path: str,
        *,
        github_repo: str | None = None,
        default_branch: str = "main",
        toolchain: str = "python",
        venv_python_path: str | None = None,
        prompt_language: str = "en",
        max_tier_allowed: int = 1,
    ) -> ProjectORM:
        """Persist a new registered project."""
        project = ProjectORM(
            slug=slug,
            name=name,
            local_path=local_path,
            github_repo=github_repo,
            default_branch=default_branch,
            toolchain=toolchain,
            venv_python_path=venv_python_path,
            prompt_language=prompt_language,
            max_tier_allowed=max_tier_allowed,
        )
        self._session.add(project)
        self._session.flush()
        return project

    def get_by_slug(self, slug: str) -> ProjectORM | None:
        """Return project matching `slug`, or None."""
        stmt = select(ProjectORM).where(ProjectORM.slug == slug)
        return self._session.scalar(stmt)

    def list_all(self, *, active_only: bool = False) -> list[ProjectORM]:
        """List registered projects ordered by slug."""
        stmt = select(ProjectORM).order_by(ProjectORM.slug.asc())
        if active_only:
            stmt = stmt.where(ProjectORM.active.is_(True))
        return list(self._session.scalars(stmt).all())

    def update_max_tier(self, slug: str, max_tier_allowed: int) -> ProjectORM | None:
        """Update `max_tier_allowed` (0..3) for `slug`; return updated ORM or None if missing."""
        tier = int(max_tier_allowed)
        if not 0 <= tier <= 3:
            raise ValueError("max_tier_allowed must be between 0 and 3.")
        project = self.get_by_slug(slug)
        if project is None:
            return None
        project.max_tier_allowed = tier
        self._session.flush()
        return project

    def update_runtime_env(self, slug: str, env: ProjectRuntimeEnv) -> ProjectORM | None:
        """Persist `ProjectRuntimeEnv` JSON on `slug`; return updated ORM or None if missing."""
        project = self.get_by_slug(slug)
        if project is None:
            return None
        project.runtime_env_json = env.to_json()
        self._session.flush()
        return project

    def deactivate(self, slug: str) -> bool:
        """Mark a project inactive; returns False if not found."""
        project = self.get_by_slug(slug)
        if project is None:
            return False
        project.active = False
        self._session.flush()
        return True


class GoalRepository:
    """Persistence operations for execution goals."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        project_id: int,
        title: str,
        goal_type: str,
        *,
        scope_glob: str = "*",
        branch_group_slug: str = "default",
        base_branch: str = "main",
        push_and_pr: bool = False,
    ) -> GoalORM:
        """Persist a new goal."""
        goal = GoalORM(
            project_id=project_id,
            title=title,
            goal_type=goal_type,
            scope_glob=scope_glob,
            branch_group_slug=branch_group_slug,
            base_branch=base_branch,
            push_and_pr=push_and_pr,
        )
        self._session.add(goal)
        self._session.flush()
        return goal

    def get(self, goal_id: int) -> GoalORM | None:
        """Return goal by primary key, or None."""
        return self._session.get(GoalORM, goal_id)

    def list_by_project(self, project_id: int) -> list[GoalORM]:
        """List goals belonging to `project_id` ordered by creation time."""
        stmt = (
            select(GoalORM)
            .where(GoalORM.project_id == project_id)
            .order_by(GoalORM.created_at.asc(), GoalORM.id.asc())
        )
        return list(self._session.scalars(stmt).all())


class TaskRepository:
    """Persistence operations for task/subtask queue entries."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        goal_id: int,
        project_id: int,
        task_type: str,
        target_path: str,
        *,
        state: str = TaskState.READY.value,
        priority: int = 100,
        parent_task_id: int | None = None,
        depth: int = 0,
        target_symbol: str | None = None,
        line_count: int = 0,
    ) -> TaskORM:
        """Persist a new task or subtask."""
        task = TaskORM(
            goal_id=goal_id,
            project_id=project_id,
            parent_task_id=parent_task_id,
            depth=depth,
            task_type=task_type,
            target_path=target_path,
            target_symbol=target_symbol,
            line_count=line_count,
            state=state,
            priority=priority,
        )
        self._session.add(task)
        self._session.flush()
        return task

    def list_by_goal(self, goal_id: int) -> list[TaskORM]:
        """List tasks belonging to `goal_id` in priority/creation order."""
        stmt = (
            select(TaskORM)
            .where(TaskORM.goal_id == goal_id)
            .order_by(TaskORM.priority.asc(), TaskORM.created_at.asc(), TaskORM.id.asc())
        )
        return list(self._session.scalars(stmt).all())

    def claim_next_ready(self) -> TaskORM | None:
        """Claim the highest-priority READY task and transition it to CLAIMED."""
        stmt = (
            select(TaskORM)
            .where(TaskORM.state == TaskState.READY.value)
            .order_by(TaskORM.priority.asc(), TaskORM.created_at.asc(), TaskORM.id.asc())
            .limit(1)
        )
        task = self._session.scalar(stmt)
        if task is None:
            return None
        task.state = TaskState.CLAIMED.value
        task.started_at = datetime.now(UTC)
        self._session.flush()
        return task
