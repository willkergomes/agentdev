"""Model-affinity goal selection and VRAM/vision/context-aware routing with cloud fallback."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.locks import is_lease_expired
from agentdev.domain.models import TaskState, TierLevel
from agentdev.domain.personas import (
    get_persona_preset,
    match_profile_selector,
    resolve_effective_llm_chain,
)
from agentdev.domain.ports import LocalModelRuntimePort
from agentdev.domain.runtime import (
    DEFAULT_MAX_BATCH_PER_MODEL,
    DEFAULT_STARVATION_MINUTES,
    ResolvedRuntimeSettings,
    RuntimeState,
)
from agentdev.domain.scheduling import AffinityCandidate, order_by_model_affinity
from agentdev.infrastructure.db.models import BranchLockORM, GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.git import build_branch_name
from agentdev.infrastructure.llm.llama_server import LlamaServerClient
from agentdev.infrastructure.llm.provider_factory import build_gateway_for_tier
from agentdev.infrastructure.project_rules import resolve_branch_pattern

from .deferred_scheduler import SqliteDeferredScheduler
from .gpu_lease import acquire_gpu_lease_in_session, release_gpu_lease_in_session
from .worker_recovery import is_local_pid_alive


@dataclass(frozen=True)
class RouteDecision:
    """Outcome of `ModelRouter.acquire_client()`."""

    ok: bool
    profile_id: str
    tier: TierLevel
    client: LlamaServerClient | None
    runtime_state: RuntimeState
    fallback_used: bool = False
    reason: str = ""


def _effective_goal_tier(task: TaskORM) -> int:
    return int(task.current_tier)


def _active_locked_branches(session: Session, now: datetime) -> set[tuple[int, str]]:
    """Return active `(project_id, branch_name)` locks, ignoring expired/dead local PIDs."""
    locked: set[tuple[int, str]] = set()
    for row in session.scalars(select(BranchLockORM)).all():
        if is_lease_expired(row.lease_expires_at, now):
            continue
        if is_local_pid_alive(row.hostname, row.pid) is False:
            continue
        locked.add((row.project_id, row.branch_name))
    return locked


def _is_task_eligible_for_role(task: TaskORM, worker_role_id: str | None) -> bool:
    """Return True if `worker_role_id` is polymorphic (`None`/`auto`) or matches `task`."""
    role_key = (worker_role_id or "").strip().lower()
    if not role_key or role_key == "auto":
        return True
    if task.role_id:
        return task.role_id.strip().lower() == role_key
    try:
        preset = get_persona_preset(role_key)
    except ValueError:
        return False
    return task.task_type.strip().lower() in preset.allowed_task_types


def select_ready_goal_ids_with_affinity(
    session: Session,
    *,
    parallel_slots: int,
    resident_profile_id: str | None = None,
    consecutive_same_profile: int = 0,
    max_batch: int = DEFAULT_MAX_BATCH_PER_MODEL,
    starvation_minutes: int = DEFAULT_STARVATION_MINUTES,
    now: datetime | None = None,
    worker_role_id: str | None = None,
) -> list[int]:
    """Select up to `parallel_slots` distinct-project goals ordered by model affinity."""
    current_time = now or datetime.now(UTC)
    SqliteDeferredScheduler().promote_due_tasks(session, now=current_time)
    locked_branches = _active_locked_branches(session, current_time)
    stmt = (
        select(GoalORM)
        .where(GoalORM.status.in_(("PLANNED", "READY", "RUNNING")))
        .order_by(GoalORM.created_at.asc(), GoalORM.id.asc())
    )
    goals = list(session.scalars(stmt).all())
    candidates: list[AffinityCandidate] = []
    for goal in goals:
        branch_pat = ""
        if any(pid == goal.project_id for pid, _ in locked_branches):
            proj = session.get(ProjectORM, goal.project_id)
            if proj is not None:
                branch_pat = resolve_branch_pattern(Path(proj.local_path), proj.runtime_env_json)
        branch = build_branch_name(
            goal.branch_group_slug,
            goal_id=goal.id,
            branch_pattern=branch_pat,
            task_type=goal.goal_type,
        )
        if (goal.project_id, branch) in locked_branches:
            continue
        ready_tasks = list(session.scalars(
            select(TaskORM)
            .where(TaskORM.goal_id == goal.id, TaskORM.state == TaskState.READY.value)
            .order_by(TaskORM.priority.asc(), TaskORM.id.asc())
        ).all())
        ready_task = next(
            (t for t in ready_tasks if _is_task_eligible_for_role(t, worker_role_id)),
            None,
        )
        if ready_task is None:
            continue
        created = ready_task.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        age_min = max(0.0, (current_time - created).total_seconds() / 60.0)
        affinity = ready_task.affinity_profile_id or goal.affinity_profile_id
        candidates.append(AffinityCandidate(
            item_id=goal.id, project_id=goal.project_id,
            effective_tier=_effective_goal_tier(ready_task),
            affinity_profile_id=affinity, priority=int(ready_task.priority), age_minutes=age_min,
        ))

    ordered = order_by_model_affinity(
        candidates,
        resident_profile_id=resident_profile_id,
        consecutive_same_profile=consecutive_same_profile,
        max_batch=max_batch,
        starvation_minutes=starvation_minutes,
    )
    selected: list[int] = []
    locked_projects: set[int] = set()
    for cand in ordered:
        if cand.project_id in locked_projects:
            continue
        selected.append(cand.item_id)
        locked_projects.add(cand.project_id)
        if len(selected) >= max(1, parallel_slots):
            break
    return selected


def select_next_ready_task_with_affinity(
    session: Session,
    goal_id: int,
    *,
    resident_profile_id: str | None = None,
    consecutive_same_profile: int = 0,
    max_batch: int = DEFAULT_MAX_BATCH_PER_MODEL,
    starvation_minutes: int = DEFAULT_STARVATION_MINUTES,
    now: datetime | None = None,
    worker_role_id: str | None = None,
) -> TaskORM | None:
    """Select the next `READY` task for `goal_id` using model-affinity batching."""
    ready_tasks = [
        t
        for t in session.scalars(
            select(TaskORM)
            .where(TaskORM.goal_id == goal_id, TaskORM.state == TaskState.READY.value)
            .order_by(TaskORM.priority.asc(), TaskORM.created_at.asc(), TaskORM.id.asc())
        ).all()
        if _is_task_eligible_for_role(t, worker_role_id)
    ]
    if not ready_tasks:
        return None
    goal = session.get(GoalORM, goal_id)
    goal_affinity = goal.affinity_profile_id if goal is not None else None
    current_time = now or datetime.now(UTC)
    tasks_by_id: dict[int, TaskORM] = {}
    candidates: list[AffinityCandidate] = []
    for task in ready_tasks:
        tasks_by_id[task.id] = task
        created = task.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        age_min = max(0.0, (current_time - created).total_seconds() / 60.0)
        candidates.append(AffinityCandidate(
            item_id=task.id, project_id=task.project_id,
            effective_tier=int(task.current_tier),
            affinity_profile_id=task.affinity_profile_id or goal_affinity,
            priority=int(task.priority), age_minutes=age_min,
        ))
    ordered = order_by_model_affinity(
        candidates,
        resident_profile_id=resident_profile_id,
        consecutive_same_profile=consecutive_same_profile,
        max_batch=max_batch,
        starvation_minutes=starvation_minutes,
    )
    return tasks_by_id[ordered[0].item_id]


def _effective_role(task: TaskORM, goal: GoalORM, worker_role_id: str | None) -> str:
    role_raw = task.role_id or goal.role_id or (
        None if (worker_role_id or "").strip().lower() in ("", "auto") else worker_role_id
    )
    return (role_raw or "").strip().lower()


def resolve_task_profile(
    session: Session,
    task: TaskORM,
    goal: GoalORM,
    *,
    worker_role_id: str | None = None,
    project_max_tier: int = 3,
) -> LlmProfileSpec | None:
    """Resolve explicit affinity profile, role chain, or capability-based fallback."""
    profiles = LlmProfileCache.get_profiles(session)
    profile_id = (task.affinity_profile_id or goal.affinity_profile_id or "").strip()
    if profile_id:
        return match_profile_selector(profile_id, profiles)
    eff_role = _effective_role(task, goal, worker_role_id)
    if not eff_role:
        return None
    try:
        persona = get_persona_preset(eff_role)
    except ValueError:
        return None
    chain = resolve_effective_llm_chain(project_max_tier, persona, available_profiles=profiles)
    for ref in chain:
        matched = match_profile_selector(ref, profiles)
        if matched is not None:
            return matched
    eff_max_tier = min(int(project_max_tier), int(persona.max_tier))
    is_ui_audit = task.task_type.strip().lower() == "ui-audit"
    candidates = [p for p in profiles if p.enabled and int(p.tier) <= eff_max_tier]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda p: (
            not p.requires_vision if is_ui_audit else False,
            int(p.tier),
            int(p.priority),
        ),
    )


def resolve_attempt_llm_client(
    model_router: ModelRouter | None, session: Session, *, task: TaskORM, goal: GoalORM,
    project_max_tier: int, worker_role_id: str | None = None,
    goal_id: int | None = None, worker_id: str | None = None,
) -> tuple[LlamaServerClient | None, int | None, str | None]:
    """Acquire a routed LLM client for a non-Tier0 task when a profile resolves."""
    t_type = task.task_type.strip().lower()
    t0 = ("lint-fix", "context", "env-discover", "env-up", "env-down", "llm-up", "llm-down")
    if model_router is None or t_type in t0:
        return None, None, None
    profile = resolve_task_profile(
        session, task, goal, worker_role_id=worker_role_id, project_max_tier=project_max_tier,
    )
    if profile is None:
        eff_role = _effective_role(task, goal, worker_role_id)
        return None, None, (
            f"ModelRouter: no enabled profile matched role={eff_role or '-'} "
            f"within max_tier={project_max_tier}; using default local client."
        )
    requires_vision = profile.requires_vision or (t_type == "ui-audit")
    decision = model_router.acquire_client(
        session, profile, project_max_tier=project_max_tier,
        requires_vision=requires_vision, estimated_context_tokens=max(0, task.line_count * 12),
        goal_id=goal.id if goal_id is None else goal_id, worker_id=worker_id,
    )
    if not decision.ok or decision.client is None:
        if decision.reason.startswith("GPU_LOCKED"):
            return None, None, decision.reason
        return None, None, f"ModelRouter rejected ({profile.profile_id}): {decision.reason}; using default local client."  # noqa: E501
    msg = (
        f"ModelRouter fallback to {decision.profile_id} "
        f"(T{int(decision.tier)}): {decision.reason}"
        if decision.fallback_used
        else f"ModelRouter -> profile={decision.profile_id} T{int(decision.tier)} "
        f"state={decision.runtime_state.value} ({decision.reason})"
    )
    return decision.client, int(decision.tier), msg


class ModelRouter:
    """Checks VRAM, vision (`mmproj`), and context budget; falls back to sanitized Tier 2."""

    def __init__(
        self,
        runtime_manager: LocalModelRuntimePort,
        settings: ResolvedRuntimeSettings,
        *,
        ledger_path: Path,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._runtime = runtime_manager
        self._settings = settings
        self._ledger_path = ledger_path
        self._env = env

    @property
    def runtime_manager(self) -> LocalModelRuntimePort:
        """Return the underlying local model runtime manager."""
        return self._runtime

    def _fallback_to_cloud(
        self,
        session: Session,
        *,
        project_max_tier: int,
        reason: str,
        preferred_profile_id: str | None = None,
    ) -> RouteDecision:
        if project_max_tier < int(TierLevel.CLOUD_FREE):
            return RouteDecision(
                ok=False, profile_id="", tier=TierLevel.LOCAL, client=None,
                runtime_state=self._runtime.state(), fallback_used=False,
                reason=f"{reason}; cloud fallback blocked by max_tier_allowed={project_max_tier}.",
            )
        adapter = build_gateway_for_tier(
            session, TierLevel.CLOUD_FREE, ledger_path=self._ledger_path, env=self._env,
            preferred_profile_id=preferred_profile_id,
        )
        if adapter is None:
            return RouteDecision(
                ok=False, profile_id="", tier=TierLevel.CLOUD_FREE, client=None,
                runtime_state=self._runtime.state(), fallback_used=False,
                reason=f"{reason}; no enabled Tier 2 cloud profile available.",
            )
        return RouteDecision(
            ok=True, profile_id=adapter.model, tier=TierLevel.CLOUD_FREE, client=adapter,
            runtime_state=self._runtime.state(), fallback_used=True, reason=reason,
        )

    def acquire_client(
        self, session: Session, profile: LlmProfileSpec, *, project_max_tier: int,
        requires_vision: bool = False, estimated_context_tokens: int = 0,
        goal_id: int | None = None, worker_id: str | None = None,
    ) -> RouteDecision:
        """Acquire a ready local `LlamaServerClient` or safely fall back to Tier 2 cloud."""
        if profile.tier != TierLevel.LOCAL:
            adapter = build_gateway_for_tier(
                session, profile.tier, ledger_path=self._ledger_path, env=self._env,
                preferred_profile_id=profile.profile_id,
            )
            if adapter is None:
                return RouteDecision(
                    ok=False, profile_id=profile.profile_id, tier=profile.tier, client=None,
                    runtime_state=self._runtime.state(),
                    reason=f"No enabled profile available for tier {profile.tier.name}.",
                )
            return RouteDecision(
                ok=True, profile_id=profile.profile_id, tier=profile.tier, client=adapter,
                runtime_state=self._runtime.state(), reason="cloud_profile",
            )
        if self._settings.usable_vram_mb > 0 and profile.vram_estimate_mb > self._settings.usable_vram_mb:  # noqa: E501
            return self._fallback_to_cloud(
                session, project_max_tier=project_max_tier, preferred_profile_id=profile.profile_id,
                reason=f"VRAM estimate {profile.vram_estimate_mb}MB exceeds usable {self._settings.usable_vram_mb}MB",  # noqa: E501
            )
        has_mmproj = bool(profile.local_runtime and profile.local_runtime.mmproj_path)
        if requires_vision and not (profile.requires_vision or has_mmproj):
            return self._fallback_to_cloud(
                session, project_max_tier=project_max_tier, preferred_profile_id=profile.profile_id,
                reason=f"Local profile '{profile.profile_id}' lacks vision/mmproj support",
            )
        max_safe_ctx = int(profile.context_window * 0.85)
        if estimated_context_tokens > max_safe_ctx:
            return self._fallback_to_cloud(
                session, project_max_tier=project_max_tier, preferred_profile_id=profile.profile_id,
                reason=f"Estimated context {estimated_context_tokens} exceeds safe local limit {max_safe_ctx}",  # noqa: E501
            )
        eff_worker = worker_id or "router"
        lease_res = acquire_gpu_lease_in_session(
            session, "default", profile_id=profile.profile_id,
            worker_id=eff_worker, goal_id=goal_id,
        )
        if not lease_res.acquired:
            return RouteDecision(
                ok=False, profile_id=profile.profile_id, tier=TierLevel.LOCAL, client=None,
                runtime_state=self._runtime.state(), reason=lease_res.reason,
            )
        session.commit()
        res = self._runtime.ensure_loaded(profile)
        if not res.ok:
            if lease_res.reason == "acquired":
                release_gpu_lease_in_session(session, worker_id=eff_worker, goal_id=goal_id)
                session.commit()
            return self._fallback_to_cloud(
                session, project_max_tier=project_max_tier, preferred_profile_id=profile.profile_id,
                reason=res.error or "Local runtime failed to load model",
            )
        client = LlamaServerClient(
            base_url=profile.base_url or "http://127.0.0.1:8080/v1",
            model=profile.model, default_temperature=profile.default_temperature,
        )
        return RouteDecision(
            ok=True, profile_id=profile.profile_id, tier=TierLevel.LOCAL,
            client=client, runtime_state=res.state, reason="local_ready",
        )
