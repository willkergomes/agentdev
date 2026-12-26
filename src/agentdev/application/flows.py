"""Checkpointed declarative cross-project flow runner backed by SQLite WAL."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.council import CouncilDeliveryMode, CouncilStatus
from agentdev.domain.flows import (
    FlowDefinition,
    FlowRunStatus,
    FlowStepKind,
    FlowStepSpec,
    flow_definition_to_dict,
    validate_flow_definition,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.config import load_json_utf8_sig
from agentdev.infrastructure.db.models_council import FlowRunORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_council import FlowRunRepository
from agentdev.infrastructure.llm.llama_server import LlamaServerClient

from .context_packer import CrossProjectContextPacker
from .council import PersonaCouncilService


class FlowRunner:
    """Executes declarative JSON flows sequentially with per-step SQLite checkpoints."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        logs_dir: Path | None = None,
        packer: CrossProjectContextPacker | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._logs_dir = logs_dir
        self._packer = packer or CrossProjectContextPacker()
        self._council = PersonaCouncilService(
            session_factory,
            logs_dir=logs_dir,
            packer=self._packer,
        )

    def load_definition(self, path: Path) -> FlowDefinition:
        """Load and validate a flow JSON file using `utf-8-sig` (BOM-safe)."""
        raw = load_json_utf8_sig(path)
        if not isinstance(raw, dict):
            raise ValueError("Flow JSON root must be an object.")
        return validate_flow_definition(raw)

    def run_flow(
        self,
        definition: FlowDefinition,
        *,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
    ) -> FlowRunORM:
        """Persist a new flow run and execute steps from index 0."""
        with self._session_factory() as session:
            row = FlowRunRepository(session).create_run(
                name=definition.name,
                definition_json=json.dumps(flow_definition_to_dict(definition)),
            )
            session.commit()
            run_id = row.id
        return self._execute_from_current_step(
            run_id,
            llm_client=llm_client,
            cloud_sanitize=cloud_sanitize,
        )

    def resume_flow(
        self,
        flow_run_id: int,
        *,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
    ) -> FlowRunORM:
        """Resume a `PAUSED_HITL` flow from its checkpointed `current_step_index`."""
        with self._session_factory() as session:
            row = FlowRunRepository(session).get_run(flow_run_id)
            if row is None:
                raise ValueError(f"Flow run #{flow_run_id} not found.")
            if row.status != FlowRunStatus.PAUSED_HITL.value:
                raise ValueError(
                    f"Flow run #{flow_run_id} is '{row.status}', expected 'PAUSED_HITL'."
                )
            row.status = FlowRunStatus.RUNNING.value
            session.commit()
        return self._execute_from_current_step(
            flow_run_id,
            llm_client=llm_client,
            cloud_sanitize=cloud_sanitize,
        )

    def _execute_from_current_step(
        self,
        flow_run_id: int,
        *,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
    ) -> FlowRunORM:
        with self._session_factory() as session:
            row = FlowRunRepository(session).get_run(flow_run_id)
            if row is None:
                raise ValueError(f"Flow run #{flow_run_id} not found.")
            definition = validate_flow_definition(json.loads(row.definition_json))
            ctx: dict[str, Any] = json.loads(row.context_json or "{}")
            start_idx = row.current_step_index

        for idx in range(start_idx, len(definition.steps)):
            step = definition.steps[idx]
            try:
                should_pause = self._run_step(
                    step,
                    ctx,
                    llm_client=llm_client,
                    cloud_sanitize=cloud_sanitize,
                )
            except Exception as exc:
                with self._session_factory() as session:
                    row = FlowRunRepository(session).get_run(flow_run_id)
                    assert row is not None
                    row.status = FlowRunStatus.FAILED.value
                    row.error_message = f"Step '{step.step_id}' failed: {exc}"
                    row.context_json = json.dumps(ctx)
                    row.finished_at = datetime.now(UTC)
                    session.commit()
                    return row

            with self._session_factory() as session:
                row = FlowRunRepository(session).get_run(flow_run_id)
                assert row is not None
                row.current_step_index = idx + 1
                row.context_json = json.dumps(ctx)
                if should_pause:
                    row.status = FlowRunStatus.PAUSED_HITL.value
                    session.commit()
                    return row
                session.commit()

        with self._session_factory() as session:
            row = FlowRunRepository(session).get_run(flow_run_id)
            assert row is not None
            row.status = FlowRunStatus.SUCCEEDED.value
            row.finished_at = datetime.now(UTC)
            session.commit()
            return row

    def _run_step(
        self,
        step: FlowStepSpec,
        ctx: dict[str, Any],
        *,
        llm_client: LlamaServerClient | None,
        cloud_sanitize: bool,
    ) -> bool:
        """Execute a single step. Returns `True` when execution must pause for HITL."""
        p = step.params
        if step.kind == FlowStepKind.CONTEXT:
            slug = str(p["project_slug"])
            subject_pkg = str(p["subject_package"]) if p.get("subject_package") else None
            with self._session_factory() as session:
                proj = ProjectRepository(session).get_by_slug(slug)
                if proj is None:
                    raise ValueError(f"Unknown project '{slug}'.")
                local_path = Path(proj.local_path)
            pack = self._packer.pack(local_path, project_slug=slug, subject_package=subject_pkg)
            packs = ctx.setdefault("context_packs", {})
            packs[slug] = {
                "package_name": pack.package_name,
                "version": pack.version,
                "consumer_imports": list(pack.consumer_imports),
            }
            return False

        if step.kind == FlowStepKind.COUNCIL:
            consult_raw = p.get("consult_slugs", ())
            consult = tuple(str(x) for x in consult_raw) if isinstance(consult_raw, list) else ()
            delivery = CouncilDeliveryMode(str(p.get("delivery_mode", "propose_only")))
            sess = self._council.run_council(
                initiator_slug=str(p["initiator_slug"]),
                subject_slug=str(p["subject_slug"]),
                topic=str(p["topic"]),
                objective=str(p.get("objective", "")),
                consult_slugs=consult,
                delivery_mode=delivery,
                max_turns=int(p.get("max_turns", 4)),
                llm_client=llm_client,
                cloud_sanitize=cloud_sanitize,
            )
            ctx["council_session_id"] = sess.id
            ctx["council_status"] = sess.status
            return sess.status == CouncilStatus.BLOCKED_HUMAN.value

        if step.kind == FlowStepKind.HITL_GATE:
            ctx["hitl_message"] = str(p.get("message", "Awaiting human approval."))
            return True

        if step.kind == FlowStepKind.ENQUEUE_GOAL:
            if ctx.get("council_session_id") and bool(p.get("from_council", True)):
                mode = CouncilDeliveryMode(str(p.get("mode", "enqueue_planned")))
                goal_ids = self._council.apply_session(int(ctx["council_session_id"]), mode=mode)
                ctx["created_goal_ids"] = goal_ids
                return False
            slug = str(p["project_slug"])
            with self._session_factory() as session:
                proj = ProjectRepository(session).get_by_slug(slug)
                if proj is None:
                    raise ValueError(f"Unknown project '{slug}'.")
                t_type = str(p.get("task_type", "docs-draft"))
                goal = GoalRepository(session).create(
                    project_id=proj.id,
                    title=str(p.get("title", f"Flow goal: {step.step_id}")),
                    goal_type=t_type,
                    branch_group_slug=str(p.get("group", "flow")),
                    base_branch=proj.default_branch,
                )
                TaskRepository(session).create(
                    goal_id=goal.id,
                    project_id=proj.id,
                    task_type=t_type,
                    target_path=str(p.get("target_path", "docs/ROADMAP.md")),
                    state=str(p.get("state", TaskState.PLANNED.value)),
                )
                session.commit()
                ctx["created_goal_ids"] = [goal.id]
            return False

        # RIPPLE_TEST
        slug = str(p["project_slug"])
        results = ctx.setdefault("ripple_results", {})
        if bool(p.get("dry_run", False)):
            results[slug] = {
                "passed": True,
                "exit_code": 0,
                "output_excerpt": "dry-run ripple check",
            }
            return False
        with self._session_factory() as session:
            proj = ProjectRepository(session).get_by_slug(slug)
            if proj is None:
                raise ValueError(f"Unknown project '{slug}'.")
            repo_path = Path(proj.local_path)
            py_exe = proj.venv_python_path or sys.executable
        extra_args = [str(a) for a in p.get("pytest_args", [])]
        proc = subprocess.run(
            [py_exe, "-m", "pytest", *extra_args],
            cwd=str(repo_path),
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        excerpt = (proc.stdout + "\n" + proc.stderr).strip()[-400:]
        results[slug] = {
            "passed": proc.returncode == 0,
            "exit_code": proc.returncode,
            "output_excerpt": excerpt,
        }
        return False
