"""Directory scope expansion and `local_queue.json` (`utf-8-sig`) migration importer."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.domain.policies import ProtectedPathPolicy
from agentdev.infrastructure.config import load_json_utf8_sig
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.git import slugify_branch_segment

_SKIP_DIR_NAMES = frozenset({"__pycache__", ".venv", "venv", ".git", "node_modules"})


@dataclass(frozen=True)
class QueueImportResult:
    """Summary returned when importing a `local_queue.json` file."""

    goal_ids: tuple[int, ...]
    tasks_created: int
    skipped_disabled: int


def expand_target_paths(
    repo_root: Path,
    raw_target: str,
    *,
    path_policy: ProtectedPathPolicy | None = None,
) -> list[str]:
    """Expand a directory target into sorted eligible `.py` files, or validate a single path."""
    policy = path_policy or ProtectedPathPolicy()
    root_resolved = repo_root.resolve()
    candidate = (root_resolved / raw_target).resolve() if raw_target.strip() else root_resolved

    if candidate.is_dir():
        try:
            candidate.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError(f"Directory escapes repository root: {raw_target}") from exc

        discovered: list[str] = []
        for py_file in sorted(candidate.rglob("*.py")):
            if any(part in _SKIP_DIR_NAMES for part in py_file.parts):
                continue
            rel_posix = py_file.relative_to(root_resolved).as_posix()
            try:
                policy.validate_read(root_resolved, rel_posix)
            except ValueError:
                continue
            discovered.append(rel_posix)
        return discovered

    resolved = policy.validate_read(root_resolved, raw_target)
    return [resolved.relative_to(root_resolved).as_posix()]


def import_json_queue(
    session: Session,
    project: ProjectORM,
    queue_file: Path,
    *,
    push_and_pr: bool = False,
    path_policy: ProtectedPathPolicy | None = None,
) -> QueueImportResult:
    """Import a `wenna-web`-compatible `local_queue.json` (`utf-8-sig`) into grouped goals."""
    data = load_json_utf8_sig(queue_file)
    raw_tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(raw_tasks, list):
        raise ValueError(f"Invalid queue JSON in {queue_file}: expected object with 'tasks' list.")

    policy = path_policy or ProtectedPathPolicy()
    repo_root = Path(project.local_path)
    grouped: dict[str, list[dict[str, object]]] = {}
    skipped_disabled = 0

    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            skipped_disabled += 1
            continue
        group_slug = slugify_branch_segment(str(item.get("group") or "default"))
        grouped.setdefault(group_slug, []).append(item)

    goal_ids: list[int] = []
    tasks_created = 0

    for group_slug, items in grouped.items():
        goal = GoalORM(
            project_id=project.id,
            title=f"Imported queue group '{group_slug}' ({queue_file.name})",
            goal_type="mixed",
            branch_group_slug=group_slug,
            base_branch=project.default_branch,
            push_and_pr=push_and_pr,
            created_by="import-queue",
        )
        session.add(goal)
        session.flush()
        goal_ids.append(goal.id)

        for idx, item in enumerate(items):
            t_type = str(item.get("type") or "").strip().lower()
            raw_target = str(
                item.get("file") or item.get("target") or item.get("source") or ""
            ).strip()
            raw_output = str(item.get("output") or "").strip() or None

            if t_type == "context":
                targets = [raw_output or "docs/.local_context_digest.md"]
            elif t_type in ("lint-fix", "docstrings", "coverage-tests") and raw_target:
                targets = expand_target_paths(repo_root, raw_target, path_policy=policy)
            elif raw_target:
                targets = [raw_target]
            else:
                continue

            for target_rel in targets:
                session.add(
                    TaskORM(
                        goal_id=goal.id,
                        project_id=project.id,
                        task_type=t_type,
                        target_path=target_rel,
                        target_symbol=raw_output if t_type == "docs-draft" else None,
                        state=TaskState.READY.value,
                        priority=100 + idx,
                    )
                )
                tasks_created += 1

    session.flush()
    return QueueImportResult(
        goal_ids=tuple(goal_ids),
        tasks_created=tasks_created,
        skipped_disabled=skipped_disabled,
    )
