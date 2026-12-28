"""Pure-Python smart backoff classification and exponential delay scheduling."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from .models import FailureCategory, TaskState

MIN_RETRY_AFTER_SECONDS = 1
MAX_RETRY_AFTER_SECONDS = 86400


class BackoffCategory(StrEnum):
    """Transient infrastructure/quota failure categories eligible for deferred retry."""

    CLOUD_5XX = "CLOUD_5XX"
    RATE_LIMIT_429 = "RATE_LIMIT_429"
    DAILY_QUOTA = "DAILY_QUOTA"
    LOCAL_LOADING = "LOCAL_LOADING"
    BRANCH_LOCKED = "BRANCH_LOCKED"
    GPU_BUSY = "GPU_BUSY"
    NETWORK_TRANSIENT = "NETWORK_TRANSIENT"


@dataclass(frozen=True)
class BackoffDecision:
    """Result of evaluating deferred retry eligibility and next wake timestamp."""

    should_defer: bool
    category: BackoffCategory
    delay_seconds: int
    next_attempt_at: datetime | None
    reason: str
    terminal_state: TaskState | None = None


_BACKOFF_SCHEDULES: dict[BackoffCategory, tuple[int, int]] = {
    BackoffCategory.CLOUD_5XX: (60, 900),
    BackoffCategory.RATE_LIMIT_429: (90, 1800),
    BackoffCategory.DAILY_QUOTA: (3600, 21600),
    BackoffCategory.LOCAL_LOADING: (30, 300),
    BackoffCategory.BRANCH_LOCKED: (45, 600),
    BackoffCategory.GPU_BUSY: (45, 600),
    BackoffCategory.NETWORK_TRANSIENT: (30, 600),
}

_RETRY_AFTER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"retry-after\s*:\s*(\d+)", re.IGNORECASE),
    re.compile(r"retry\s+after\s+(\d+)\s*s\b", re.IGNORECASE),
    re.compile(r"retry\s+in\s+(\d+)\s*s\b", re.IGNORECASE),
)

_NON_DEFERRABLE_RE = re.compile(
    r"syntax\s*error|indentationerror|assertionerror|missing\s+api[\s_]?key|"
    r"invalid\s+api[\s_]?key|\b(?:401|403|unauthorized|forbidden)\b|"
    r"\bruff\b|\bmypy\b|\bpytest\b|search\s+block\s+not\s+found",
    re.IGNORECASE,
)

# DAILY_QUOTA precedes RATE_LIMIT_429; NETWORK_TRANSIENT precedes CLOUD_5XX for
# "temporarily unavailable" vs generic "UNAVAILABLE".
_CATEGORY_PATTERNS: tuple[tuple[BackoffCategory, re.Pattern[str]], ...] = (
    (BackoffCategory.DAILY_QUOTA, re.compile(r"daily\s+quota|quota\s+exceeded|per\s+day|\brpd\b", re.I)),  # noqa: E501
    (BackoffCategory.RATE_LIMIT_429, re.compile(r"\b429\b|rate\s+limit|too\s+many\s+requests|resource_exhausted", re.I)),  # noqa: E501
    (BackoffCategory.NETWORK_TRANSIENT, re.compile(r"timed\s+out|readtimeout|connection\s+reset|temporarily\s+unavailable|winerror\s+10054", re.I)),  # noqa: E501
    (BackoffCategory.CLOUD_5XX, re.compile(r"\b(?:502|503|504)\b|\bunavailable\b|high\s+demand|overloaded", re.I)),  # noqa: E501
    (BackoffCategory.LOCAL_LOADING, re.compile(r"loading\s+model|model\s+loading|warming\s+up|llama_loading", re.I)),  # noqa: E501
    (BackoffCategory.GPU_BUSY, re.compile(r"gpu_locked|gpu_busy|gpu\s+lease\s+held", re.I)),  # noqa: E501
    (BackoffCategory.BRANCH_LOCKED, re.compile(r"locked_by_worker|branch\s+is\s+locked|lock\s+held", re.I)),  # noqa: E501
)

_NON_DEFERRABLE_FAILURE_CATEGORIES = frozenset({
    FailureCategory.INFRA_FATAL, FailureCategory.CAPACITY_SCOPE,
    FailureCategory.CAPACITY_REASONING, FailureCategory.SAFETY_BLOCKED,
})


def parse_retry_after_seconds(text: str) -> int | None:
    """Extract Retry-After delay in seconds from error text, clamped to `[1, 86400]`."""
    for pattern in _RETRY_AFTER_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            return max(MIN_RETRY_AFTER_SECONDS, min(MAX_RETRY_AFTER_SECONDS, int(match.group(1))))
    return None


def classify_deferrable_error(
    error_text: str,
    failure_category: FailureCategory | None = None,
) -> BackoffCategory | None:
    """Classify a transient error eligible for deferred retry, or return `None`."""
    if failure_category in _NON_DEFERRABLE_FAILURE_CATEGORIES:
        return None
    if not error_text or not error_text.strip() or _NON_DEFERRABLE_RE.search(error_text):
        return None
    for category, pattern in _CATEGORY_PATTERNS:
        if pattern.search(error_text):
            return category
    return None


def compute_backoff_decision(
    category: BackoffCategory,
    *,
    defer_count: int,
    max_defers: int,
    now: datetime,
    retry_after_seconds: int | None = None,
) -> BackoffDecision:
    """Compute exponential backoff delay or `BLOCKED_HUMAN` exhaustion decision."""
    now_utc = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    if defer_count >= max_defers:
        return BackoffDecision(
            should_defer=False, category=category, delay_seconds=0, next_attempt_at=None,
            reason=f"{category.value} exhausted max_defers ({defer_count}/{max_defers})",
            terminal_state=TaskState.BLOCKED_HUMAN,
        )
    base_seconds, cap_seconds = _BACKOFF_SCHEDULES[category]
    delay = min(cap_seconds, base_seconds * (2 ** max(0, defer_count)))
    if retry_after_seconds is not None:
        clamped = max(MIN_RETRY_AFTER_SECONDS, min(MAX_RETRY_AFTER_SECONDS, retry_after_seconds))
        cap = MAX_RETRY_AFTER_SECONDS if category == BackoffCategory.DAILY_QUOTA else cap_seconds
        delay = min(cap, max(delay, clamped))
    return BackoffDecision(
        should_defer=True, category=category, delay_seconds=delay,
        next_attempt_at=now_utc + timedelta(seconds=delay),
        reason=f"{category.value} defer #{defer_count + 1}/{max_defers} (+{delay}s)",
    )
