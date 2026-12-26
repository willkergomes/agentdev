"""Pure-domain Smart Circuit Breaker reflection policy and FinOps baseline math."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .models import FailureCategory, TierLevel


class ReflectionDecision(StrEnum):
    """Canonical action emitted after evaluating an execution failure."""

    RETRY_SAME_TIER = "RETRY_SAME_TIER"
    WAIT_OR_FAILOVER_SAME_TIER = "WAIT_OR_FAILOVER_SAME_TIER"
    SPLIT_SUBTASKS = "SPLIT_SUBTASKS"
    ESCALATE_NEXT_TIER = "ESCALATE_NEXT_TIER"
    BLOCK_HUMAN = "BLOCK_HUMAN"
    ROLLBACK_STOP = "ROLLBACK_STOP"


@dataclass(frozen=True)
class ReflectionContext:
    """Inputs required to decide the next step after a task attempt fails."""

    failure: FailureCategory
    current_tier: TierLevel
    retries_on_tier: int
    max_retries_per_tier: int
    max_tier_allowed: TierLevel
    depth: int = 0
    max_subtask_depth: int = 2
    tier3_auto_budget_micro_usd: int = 0
    has_healthy_same_tier_sibling: bool = False


@dataclass(frozen=True)
class ReflectionOutcome:
    """Deterministic reflection decision with optional target tier and rationale."""

    decision: ReflectionDecision
    next_tier: TierLevel | None = None
    reason: str = ""


def _escalate_or_block(ctx: ReflectionContext, prefix: str) -> ReflectionOutcome:
    if ctx.current_tier >= ctx.max_tier_allowed:
        return ReflectionOutcome(
            decision=ReflectionDecision.BLOCK_HUMAN,
            next_tier=None,
            reason=f"{prefix}: already at max_tier_allowed ({ctx.max_tier_allowed.name}).",
        )
    candidate = TierLevel(int(ctx.current_tier) + 1)
    if candidate == TierLevel.FRONTIER and ctx.tier3_auto_budget_micro_usd <= 0:
        return ReflectionOutcome(
            decision=ReflectionDecision.BLOCK_HUMAN,
            next_tier=TierLevel.FRONTIER,
            reason=f"{prefix}: Tier 3 requires human approval (auto budget is 0).",
        )
    return ReflectionOutcome(
        decision=ReflectionDecision.ESCALATE_NEXT_TIER,
        next_tier=candidate,
        reason=f"{prefix}: escalating from {ctx.current_tier.name} to {candidate.name}.",
    )


def decide_reflection(ctx: ReflectionContext) -> ReflectionOutcome:
    """Classify a failure into a deterministic recovery decision."""
    if ctx.failure == FailureCategory.SAFETY_BLOCKED:
        return ReflectionOutcome(
            decision=ReflectionDecision.ROLLBACK_STOP,
            next_tier=None,
            reason="Blocked by safety/path/redaction guard.",
        )

    if ctx.failure == FailureCategory.INFRA_TRANSIENT:
        return ReflectionOutcome(
            decision=ReflectionDecision.WAIT_OR_FAILOVER_SAME_TIER,
            next_tier=ctx.current_tier,
            reason="Transient infrastructure failure; never escalate to paid tier.",
        )

    if ctx.failure == FailureCategory.INFRA_FATAL:
        if ctx.has_healthy_same_tier_sibling:
            return ReflectionOutcome(
                decision=ReflectionDecision.WAIT_OR_FAILOVER_SAME_TIER,
                next_tier=ctx.current_tier,
                reason="Profile unavailable; failing over to healthy sibling in same tier.",
            )
        return ReflectionOutcome(
            decision=ReflectionDecision.BLOCK_HUMAN,
            next_tier=None,
            reason="Fatal profile failure with no healthy sibling in same tier.",
        )

    if ctx.failure == FailureCategory.CAPACITY_SCOPE:
        if ctx.depth < ctx.max_subtask_depth:
            return ReflectionOutcome(
                decision=ReflectionDecision.SPLIT_SUBTASKS,
                next_tier=ctx.current_tier,
                reason="Scope exceeds local context window; splitting into smaller subtasks.",
            )
        return _escalate_or_block(ctx, "Max subtask depth reached on scope overflow")

    # CAPACITY_REASONING
    if ctx.retries_on_tier < ctx.max_retries_per_tier:
        return ReflectionOutcome(
            decision=ReflectionDecision.RETRY_SAME_TIER,
            next_tier=ctx.current_tier,
            reason=(
                f"Retrying on {ctx.current_tier.name} "
                f"({ctx.retries_on_tier + 1}/{ctx.max_retries_per_tier})."
            ),
        )
    return _escalate_or_block(ctx, "Retries exhausted on current tier")


def compute_baseline_cloud_cost_micro_usd(
    input_tokens: int,
    output_tokens: int,
    *,
    input_per_1m_usd: float = 3.0,
    output_per_1m_usd: float = 15.0,
) -> int:
    """Compute reference frontier cost in integer `micro_usd` (`1_000_000 = $1.00`)."""
    in_tok = max(0, input_tokens)
    out_tok = max(0, output_tokens)
    in_micro_per_1m = round(input_per_1m_usd * 1_000_000)
    out_micro_per_1m = round(output_per_1m_usd * 1_000_000)
    return (in_tok * in_micro_per_1m + out_tok * out_micro_per_1m) // 1_000_000
