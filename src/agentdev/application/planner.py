"""Deterministic and LLM-assisted queue planner proposing prioritized tasks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agentkit.structured import ExtractionError, extract_json
from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.domain.policies import MAX_LOCAL_FILE_LINES, ProtectedPathPolicy
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.llm import LlamaServerClient, sanitize_for_cloud
from agentdev.infrastructure.toolchains import (
    build_python_repo_map,
    collect_undocumented_functions,
)

from .queue_importer import expand_target_paths

_VALID_TYPES = frozenset(
    {
        "context",
        "lint-fix",
        "docstrings",
        "coverage-tests",
        "docs-draft",
        "bugfix",
        "refactor",
        "ui-audit",
    }
)


@dataclass(frozen=True)
class ProposedTask:
    """Single task proposal emitted by deterministic or LLM-assisted planning."""

    task_type: str
    target_path: str
    recommended_tier: int
    recommended_depth: int
    priority: int
    rationale: str
    line_count: int = 0


def _has_test_file(repo_root: Path, stem: str) -> bool:
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        return False
    return any(
        tests_dir.rglob(name)
        for name in (f"test_{stem}.py", f"test_auto_{stem}.py")
    )


class QueuePlannerService:
    """Analyzes repositories to propose and enqueue structured task queues."""

    def __init__(self, *, path_policy: ProtectedPathPolicy | None = None) -> None:
        self._policy = path_policy or ProtectedPathPolicy()

    def propose_deterministic(
        self,
        repo_root: Path,
        *,
        scope: str = "src",
        max_proposals: int = 20,
    ) -> list[ProposedTask]:
        """Scan `scope` at Tier 0 (0 tokens) and propose safe, prioritized tasks."""
        root = repo_root.resolve()
        proposals: list[ProposedTask] = []

        digest_path = root / "docs" / ".local_context_digest.md"
        if not digest_path.is_file():
            proposals.append(
                ProposedTask(
                    task_type="context",
                    target_path="docs/.local_context_digest.md",
                    recommended_tier=0,
                    recommended_depth=0,
                    priority=10,
                    rationale="Missing deterministic AST context digest.",
                )
            )

        try:
            py_files = expand_target_paths(root, scope, path_policy=self._policy)
        except ValueError:
            py_files = []

        for rel in py_files:
            if len(proposals) >= max_proposals:
                break
            abs_path = root / rel
            if not abs_path.is_file():
                continue
            try:
                source = abs_path.read_text(encoding="utf-8")
            except OSError:
                continue
            line_count = len(source.splitlines())
            try:
                undoc = collect_undocumented_functions(source)
            except SyntaxError:
                continue

            if undoc:
                proposals.append(
                    ProposedTask(
                        task_type="docstrings",
                        target_path=rel,
                        recommended_tier=1,
                        recommended_depth=1 if line_count > MAX_LOCAL_FILE_LINES else 0,
                        priority=20,
                        rationale=f"{len(undoc)} undocumented function(s) ({line_count} lines).",
                        line_count=line_count,
                    )
                )
                if len(proposals) >= max_proposals:
                    break

            if abs_path.name != "__init__.py" and not _has_test_file(root, abs_path.stem):
                proposals.append(
                    ProposedTask(
                        task_type="coverage-tests",
                        target_path=rel,
                        recommended_tier=1 if line_count <= MAX_LOCAL_FILE_LINES else 2,
                        recommended_depth=0,
                        priority=40,
                        rationale=(
                            f"No unit test found for {abs_path.stem}.py ({line_count} lines)."
                        ),
                        line_count=line_count,
                    )
                )

        return proposals[:max_proposals]

    def propose_with_llm(
        self,
        repo_root: Path,
        llm: LlamaServerClient,
        *,
        scope: str = "src",
        objective: str = "",
        rules_context: str = "",
        cloud_sanitize: bool = False,
        max_proposals: int = 15,
    ) -> list[ProposedTask]:
        """Ask an LLM (local or cloud) to propose a prioritized queue, falling back to Tier 0."""
        root = repo_root.resolve()
        repo_map = build_python_repo_map(root, scope=scope)[:10_000]
        obj_text = objective.strip() or "Improve test coverage, docstrings, and code quality."
        rules_block = f"\n\n{rules_context.strip()}" if rules_context.strip() else ""
        prompt_body = (
            f"Objective: {obj_text}\n\n"
            f"Scope: {scope}\n"
            f"Max tasks: {max_proposals}{rules_block}\n\n"
            f"Repository AST Map:\n{repo_map}\n\n"
            "Return ONLY a JSON object matching:\n"
            '{"tasks": [{"task_type": "context|lint-fix|docstrings|coverage-tests|docs-draft|'
            'bugfix|refactor|ui-audit", "target_path": "rel/path.py", "recommended_tier": 0, '
            '"recommended_depth": 0, "priority": 20, "rationale": "short reason"}]}'
        )
        if cloud_sanitize:
            san = sanitize_for_cloud(prompt_body, external_untrusted=False)
            if not san.allowed:
                return self.propose_deterministic(root, scope=scope, max_proposals=max_proposals)
            prompt_body = san.wrapped_text

        sys_prompt = (
            "You are a principal software architect planning safe, atomic coding tasks for "
            "autonomous workers. Respond ONLY with valid JSON."
        )
        res = llm.chat(sys_prompt, prompt_body, max_tokens=1536)
        if not res.ok:
            return self.propose_deterministic(root, scope=scope, max_proposals=max_proposals)

        try:
            data = extract_json(res.text, expect_object=True)
        except ExtractionError:
            return self.propose_deterministic(root, scope=scope, max_proposals=max_proposals)

        raw_tasks = data.get("tasks")
        if not isinstance(raw_tasks, list):
            return self.propose_deterministic(root, scope=scope, max_proposals=max_proposals)

        validated: list[ProposedTask] = []
        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            t_type = str(item.get("task_type") or "").strip().lower()
            raw_path = str(item.get("target_path") or "").strip()
            if t_type not in _VALID_TYPES or not raw_path:
                continue
            try:
                if t_type == "ui-audit" and raw_path.startswith(("/", "http://", "https://")):
                    rel_path = raw_path
                elif t_type in ("context", "ui-audit"):
                    rel_path = (
                        self._policy.validate_write(root, raw_path).relative_to(root).as_posix()
                    )
                else:
                    rel_path = (
                        self._policy.validate_read(root, raw_path).relative_to(root).as_posix()
                    )
            except ValueError:
                continue

            resolved = root / rel_path
            line_count = (
                len(resolved.read_text(encoding="utf-8", errors="ignore").splitlines())
                if resolved.is_file()
                else 0
            )
            tier = max(0, min(3, int(item.get("recommended_tier", 1))))
            depth = max(0, min(2, int(item.get("recommended_depth", 0))))
            priority = max(1, min(999, int(item.get("priority", 50))))
            rationale = str(item.get("rationale") or "").strip()[:400]
            validated.append(
                ProposedTask(
                    task_type=t_type,
                    target_path=rel_path,
                    recommended_tier=tier,
                    recommended_depth=depth,
                    priority=priority,
                    rationale=rationale,
                    line_count=line_count,
                )
            )
            if len(validated) >= max_proposals:
                break

        return validated or self.propose_deterministic(
            root, scope=scope, max_proposals=max_proposals
        )

    def enqueue_proposals(
        self,
        session: Session,
        project: ProjectORM,
        proposals: Sequence[ProposedTask],
        *,
        title: str,
        group_slug: str = "planned",
        push_and_pr: bool = False,
    ) -> tuple[int, list[int]]:
        """Persist proposed tasks as a new `GoalORM` and `READY` `TaskORM` rows."""
        goal = GoalORM(
            project_id=project.id,
            title=title[:250],
            goal_type="mixed",
            branch_group_slug=group_slug,
            base_branch=project.default_branch,
            push_and_pr=push_and_pr,
            created_by="planner",
        )
        session.add(goal)
        session.flush()

        task_ids: list[int] = []
        for prop in proposals:
            eff_tier = min(max(0, prop.recommended_tier), max(0, project.max_tier_allowed))
            symbol = (
                prop.rationale[:500]
                if prop.task_type in ("bugfix", "refactor")
                else None
            )
            task = TaskORM(
                goal_id=goal.id,
                project_id=project.id,
                task_type=prop.task_type,
                target_path=prop.target_path,
                target_symbol=symbol,
                line_count=prop.line_count,
                state=TaskState.READY.value,
                current_tier=eff_tier,
                priority=prop.priority,
            )
            session.add(task)
            session.flush()
            task_ids.append(task.id)
        session.flush()
        return goal.id, task_ids
