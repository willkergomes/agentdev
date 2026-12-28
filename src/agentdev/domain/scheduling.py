"""Pure model-affinity batch scheduler with anti-starvation aging."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from .runtime import DEFAULT_MAX_BATCH_PER_MODEL, DEFAULT_STARVATION_MINUTES


@dataclass(frozen=True)
class AffinityCandidate:
    """Lightweight scheduling descriptor for a ready task or goal."""

    item_id: int
    project_id: int
    effective_tier: int
    affinity_profile_id: str | None
    priority: int
    age_minutes: float


def score_task_affinity(
    candidate: AffinityCandidate,
    *,
    resident_profile_id: str | None,
    batch_size_for_profile: int,
    max_batch: int = DEFAULT_MAX_BATCH_PER_MODEL,
    starvation_minutes: int = DEFAULT_STARVATION_MINUTES,
) -> float:
    """Compute the Spec 018 affinity score for a single candidate."""
    safe_max_batch = max(1, max_batch)
    score = 0.0
    if candidate.effective_tier == 0:
        score += 10_000.0
    if (
        resident_profile_id
        and candidate.affinity_profile_id
        and candidate.affinity_profile_id == resident_profile_id
    ):
        score += 5_000.0
    if candidate.effective_tier >= 2:
        score += 2_000.0
    if candidate.affinity_profile_id:
        ratio = min(1.0, max(0.0, batch_size_for_profile / safe_max_batch))
        score += 1_000.0 * ratio
    if candidate.age_minutes >= starvation_minutes:
        score += 500.0
    score -= float(candidate.priority)
    return score


def order_by_model_affinity(
    candidates: Sequence[AffinityCandidate],
    *,
    resident_profile_id: str | None = None,
    consecutive_same_profile: int = 0,
    max_batch: int = DEFAULT_MAX_BATCH_PER_MODEL,
    starvation_minutes: int = DEFAULT_STARVATION_MINUTES,
) -> list[AffinityCandidate]:
    """Order candidates to minimize local cold starts while preventing starvation."""
    if not candidates:
        return []

    counts: Counter[str] = Counter(
        c.affinity_profile_id for c in candidates if c.affinity_profile_id
    )
    has_other_profile = any(
        c.affinity_profile_id != resident_profile_id for c in candidates
    )
    rotating = bool(
        resident_profile_id
        and consecutive_same_profile >= max(1, max_batch)
        and has_other_profile
    )
    effective_resident = None if rotating else resident_profile_id

    def _sort_key(c: AffinityCandidate) -> tuple[int, float, float, int]:
        batch_sz = counts.get(c.affinity_profile_id, 0) if c.affinity_profile_id else 0
        s = score_task_affinity(
            c,
            resident_profile_id=effective_resident,
            batch_size_for_profile=batch_sz,
            max_batch=max_batch,
            starvation_minutes=starvation_minutes,
        )
        deprioritize = 1 if (rotating and c.affinity_profile_id == resident_profile_id) else 0
        return (deprioritize, -s, -c.age_minutes, c.item_id)

    return sorted(candidates, key=_sort_key)
