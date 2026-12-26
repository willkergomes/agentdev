"""Unit tests for pure domain escalation policy and AST auto-splitter."""

from __future__ import annotations

from pathlib import Path

from agentdev.application import plan_ast_chunks, split_task_into_subtasks
from agentdev.domain import (
    FailureCategory,
    ReflectionContext,
    ReflectionDecision,
    TierLevel,
    compute_baseline_cloud_cost_micro_usd,
    decide_reflection,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)


def test_decide_reflection_all_categories() -> None:
    # SAFETY_BLOCKED -> ROLLBACK_STOP
    out = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.SAFETY_BLOCKED,
            current_tier=TierLevel.LOCAL,
            retries_on_tier=0,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.FRONTIER,
        )
    )
    assert out.decision == ReflectionDecision.ROLLBACK_STOP

    # INFRA_TRANSIENT -> stay on same tier (never jump to paid)
    out = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.INFRA_TRANSIENT,
            current_tier=TierLevel.LOCAL,
            retries_on_tier=2,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.FRONTIER,
        )
    )
    assert out.decision == ReflectionDecision.WAIT_OR_FAILOVER_SAME_TIER
    assert out.next_tier == TierLevel.LOCAL

    # INFRA_FATAL with and without sibling
    out_sib = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.INFRA_FATAL,
            current_tier=TierLevel.CLOUD_FREE,
            retries_on_tier=0,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.FRONTIER,
            has_healthy_same_tier_sibling=True,
        )
    )
    assert out_sib.decision == ReflectionDecision.WAIT_OR_FAILOVER_SAME_TIER

    out_nosib = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.INFRA_FATAL,
            current_tier=TierLevel.CLOUD_FREE,
            retries_on_tier=0,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.FRONTIER,
            has_healthy_same_tier_sibling=False,
        )
    )
    assert out_nosib.decision == ReflectionDecision.BLOCK_HUMAN

    # CAPACITY_SCOPE -> split before escalating
    out_split = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_SCOPE,
            current_tier=TierLevel.LOCAL,
            retries_on_tier=0,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.CLOUD_FREE,
            depth=0,
            max_subtask_depth=2,
        )
    )
    assert out_split.decision == ReflectionDecision.SPLIT_SUBTASKS

    out_max_depth = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_SCOPE,
            current_tier=TierLevel.LOCAL,
            retries_on_tier=0,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.CLOUD_FREE,
            depth=2,
            max_subtask_depth=2,
        )
    )
    assert out_max_depth.decision == ReflectionDecision.ESCALATE_NEXT_TIER
    assert out_max_depth.next_tier == TierLevel.CLOUD_FREE

    # CAPACITY_REASONING -> retry -> escalate -> Tier 3 human gate
    out_retry = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_REASONING,
            current_tier=TierLevel.LOCAL,
            retries_on_tier=1,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.CLOUD_FREE,
        )
    )
    assert out_retry.decision == ReflectionDecision.RETRY_SAME_TIER

    out_t3_blocked = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_REASONING,
            current_tier=TierLevel.CLOUD_FREE,
            retries_on_tier=2,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.FRONTIER,
            tier3_auto_budget_micro_usd=0,
        )
    )
    assert out_t3_blocked.decision == ReflectionDecision.BLOCK_HUMAN
    assert out_t3_blocked.next_tier == TierLevel.FRONTIER

    out_t3_allowed = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_REASONING,
            current_tier=TierLevel.CLOUD_FREE,
            retries_on_tier=2,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.FRONTIER,
            tier3_auto_budget_micro_usd=500_000,
        )
    )
    assert out_t3_allowed.decision == ReflectionDecision.ESCALATE_NEXT_TIER
    assert out_t3_allowed.next_tier == TierLevel.FRONTIER

    out_cap = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_REASONING,
            current_tier=TierLevel.LOCAL,
            retries_on_tier=2,
            max_retries_per_tier=2,
            max_tier_allowed=TierLevel.LOCAL,
        )
    )
    assert out_cap.decision == ReflectionDecision.BLOCK_HUMAN


def test_compute_baseline_cloud_cost_micro_usd() -> None:
    # 1M input @ $3 + 1M output @ $15 = $18 = 18_000_000 micro_usd
    assert compute_baseline_cloud_cost_micro_usd(1_000_000, 1_000_000) == 18_000_000
    assert compute_baseline_cloud_cost_micro_usd(0, 0) == 0


def test_plan_ast_chunks_and_split_task_into_subtasks(tmp_path: Path) -> None:
    def _make_fn(name: str, body_lines: int) -> str:
        body = "\n".join("    x = 1" for _ in range(body_lines))
        return f"def {name}() -> None:\n{body}\n"

    source = "\n\n".join(
        [
            _make_fn("fn_a", 15),
            _make_fn("fn_b", 15),
            _make_fn("fn_c", 15),
        ]
    )
    chunks = plan_ast_chunks(source, max_chunk_lines=30)
    assert len(chunks) >= 2
    assert sum(len(c.symbols) for c in chunks) == 3

    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "Doc", "docstrings")
            task = TaskRepository(session).create(goal.id, proj.id, "docstrings", "src/big.py")
            session.commit()

            # Depth limit blocks splitting
            assert split_task_into_subtasks(session, task, source, max_subtask_depth=0) == []

            children = split_task_into_subtasks(
                session, task, source, max_subtask_depth=2, max_chunk_lines=30
            )
            assert len(children) == len(chunks)
            assert task.state == TaskState.WAITING_SUBTASKS.value
            assert all(c.parent_task_id == task.id for c in children)
            assert all(c.depth == 1 for c in children)
            assert all(c.state == TaskState.READY.value for c in children)
    finally:
        engine.dispose()
