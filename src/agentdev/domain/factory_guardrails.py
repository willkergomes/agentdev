"""Pure domain contracts and safety checks for factory guardrails and defect handoffs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_CODE_MUTATING_TYPES: frozenset[str] = frozenset({"bugfix", "refactor", "docstrings", "lint-fix"})
_NO_OP_CHECK_TYPES: frozenset[str] = frozenset({"bugfix", "refactor"})
_SPLITTABLE_SEVERITIES: frozenset[str] = frozenset({"CRITICAL", "MINOR"})
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class FactoryGuardrailConfig:
    """Immutable limits governing review loops, defect splitting, and diff blast radius."""

    max_review_cycles: int = 2
    max_defects_per_audit: int = 5
    max_changed_files: int = 10
    max_diff_lines: int = 500

    def __post_init__(self) -> None:
        if self.max_review_cycles < 0:
            raise ValueError("max_review_cycles must be >= 0")
        for name in ("max_defects_per_audit", "max_changed_files", "max_diff_lines"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")


@dataclass(frozen=True)
class GuardrailViolation:
    """Structured violation emitted by pure factory guardrail checks."""

    code: str
    detail: str
    action: str  # "BLOCK_HUMAN" | "FAIL"


def _norm(value: Any) -> str:
    return _WS_RE.sub(" ", str(value or "").strip().lower())


def defect_fingerprint(route: str, viewport: str, title: str) -> str:
    """Return a stable 16-char SHA-256 fingerprint for deduplicating visual audit defects."""
    raw = "|".join((_norm(route), _norm(viewport), _norm(title)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _field(item: Any, key: str, default: str = "") -> str:
    raw = item.get(key) if isinstance(item, Mapping) else getattr(item, key, None)
    return str(default if raw is None or raw == "" else raw)


def select_defects_for_split(
    defects: Sequence[Any],
    *,
    existing_fingerprints: frozenset[str] | set[str] = frozenset(),
    max_defects: int = 5,
) -> list[dict[str, str]]:
    """Filter `CRITICAL`/`MINOR`, deduplicate by fingerprint, sort `CRITICAL` first, and cap."""
    cap = max(0, int(max_defects))
    if cap == 0:
        return []
    seen = set(existing_fingerprints)
    selected: list[dict[str, str]] = []
    for item in defects:
        sev = _field(item, "severity").strip().upper()
        title = _field(item, "title").strip()
        if sev not in _SPLITTABLE_SEVERITIES or not title:
            continue
        route = _field(item, "route", "/").strip() or "/"
        viewport = _field(item, "viewport").strip()
        fp = defect_fingerprint(route, viewport, title)
        if fp in seen:
            continue
        seen.add(fp)
        selected.append({
            "severity": sev, "title": title, "detail": _field(item, "detail", title).strip(),
            "route": route, "viewport": viewport, "selector": _field(item, "selector").strip(),
            "fingerprint": fp,
        })
    selected.sort(key=lambda d: 0 if d["severity"] == "CRITICAL" else 1)
    return selected[:cap]


def check_diff_blast_radius(
    changed_paths_count: int, diff_lines: int, config: FactoryGuardrailConfig
) -> GuardrailViolation | None:
    """Block commits exceeding configured changed-file or diff-line blast radius limits."""
    if changed_paths_count > config.max_changed_files:
        msg = (
            f"Changed files ({changed_paths_count}) > "
            f"max_changed_files ({config.max_changed_files})."
        )
        return GuardrailViolation("BLAST_RADIUS_FILES", msg, "BLOCK_HUMAN")
    if diff_lines > config.max_diff_lines:
        msg = f"Diff size ({diff_lines} lines) > max_diff_lines ({config.max_diff_lines})."
        return GuardrailViolation("BLAST_RADIUS_LINES", msg, "BLOCK_HUMAN")
    return None


def check_no_op_code_task(
    task_type: str, changed_paths_count: int, *, dry_run: bool = False
) -> GuardrailViolation | None:
    """Fail `bugfix`/`refactor` runs that succeed without modifying any file."""
    t_type = task_type.strip().lower()
    if not dry_run and t_type in _NO_OP_CHECK_TYPES and changed_paths_count == 0:
        return GuardrailViolation(
            "NO_OP_CODE_TASK", f"Code task '{t_type}' produced zero changed files.", "FAIL"
        )
    return None


def check_review_cycle_limit(
    review_cycle: int, max_review_cycles: int
) -> GuardrailViolation | None:
    """Block further automated handoffs once `review_cycle` reaches `max_review_cycles`."""
    if int(review_cycle) >= int(max_review_cycles):
        msg = f"Review cycle ({review_cycle}) >= max_review_cycles ({max_review_cycles})."
        return GuardrailViolation("MAX_REVIEW_CYCLES", msg, "BLOCK_HUMAN")
    return None


def check_goal_budget_guard(
    spent_micro_usd: int, max_cost_micro_usd: int
) -> GuardrailViolation | None:
    """Block execution when integer `micro_usd` spend reaches a positive goal cap."""
    cap, spent = int(max_cost_micro_usd), int(spent_micro_usd)
    if cap > 0 and spent >= cap:
        msg = f"Goal spend ({spent} micro_usd) reached budget cap ({cap} micro_usd)."
        return GuardrailViolation("GOAL_BUDGET_EXCEEDED", msg, "BLOCK_HUMAN")
    return None


def check_persona_write_guard(
    task_type: str, changed_paths_count: int, allowed_actions: Sequence[str]
) -> GuardrailViolation | None:
    """Block file edits made under a persona lacking `edit_worktree` on code-mutating tasks."""
    t_type = task_type.strip().lower()
    if (
        changed_paths_count > 0
        and t_type in _CODE_MUTATING_TYPES
        and "edit_worktree" not in allowed_actions
    ):
        msg = f"Persona lacks 'edit_worktree' permission for mutating task '{t_type}'."
        return GuardrailViolation("PERSONA_WRITE_FORBIDDEN", msg, "BLOCK_HUMAN")
    return None
