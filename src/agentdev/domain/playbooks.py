"""Pure domain contracts, presets, and veto rules for autonomous Playbook simulations."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .cosmic_names import ROLE_COSMIC_DEFAULTS


class PlaybookMode(StrEnum):
    """Execution safety mode for a Playbook simulation run."""

    SIMULATE = "simulate"
    STAGE = "stage"


class PlaybookOrchestrationMode(StrEnum):
    """Turn orchestration strategy inside a Playbook room."""

    STRUCTURED = "structured"
    FREE_CHAT = "free_chat"


class PlaybookRunStatus(StrEnum):
    """Lifecycle status of a persisted Playbook run."""

    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PAUSED_HITL = "PAUSED_HITL"
    FAILED = "FAILED"


class PlaybookStopReason(StrEnum):
    """Explicit termination reason recorded for every completed/paused Playbook run."""

    GOAL_MET = "GOAL_MET"
    TIME_LIMIT = "TIME_LIMIT"
    MAX_ROUNDS = "MAX_ROUNDS"
    COST_CAP = "COST_CAP"
    BLOCKED_HUMAN = "BLOCKED_HUMAN"
    ERROR = "ERROR"


@dataclass(frozen=True)
class PlaybookCastMember:
    """Single role/persona seat participating inside a Playbook room."""

    role_id: str
    council_seat: str
    skill_refs: tuple[str, ...] = ()
    persona_slug: str | None = None
    cosmic_id: str | None = None


@dataclass(frozen=True)
class PlaybookDefinition:
    """Validated declarative definition of an autonomous Playbook simulation."""

    name: str
    description: str
    project_slugs: tuple[str, ...]
    cast: tuple[PlaybookCastMember, ...]
    goal_criterion: str = "consensus_reached"
    max_wall_minutes: int = 15
    max_rounds: int = 3
    max_cost_micro_usd: int = 0
    default_mode: PlaybookMode = PlaybookMode.SIMULATE
    orchestration_mode: PlaybookOrchestrationMode = PlaybookOrchestrationMode.STRUCTURED
    max_turns: int = 12


@dataclass(frozen=True)
class CapturedScenario:
    """Candidate test scenario captured during a Playbook simulation."""

    scenario_id: str
    title: str
    given_when_then: str
    target_path: str
    priority: int
    source_role: str


BUILTIN_SQUAD_PRESETS: dict[str, tuple[PlaybookCastMember, ...]] = {
    "solo-overnight": (
        PlaybookCastMember("doc_specialist", "PROPOSER", ("python-docstrings-fim",)),
        PlaybookCastMember("tester", "MAINTAINER", ("pytest-edge-cases",)),
    ),
    "lean-product-squad": (
        PlaybookCastMember("product_manager", "PROPOSER", ("prd-spec-authoring",)),
        PlaybookCastMember("architect", "MAINTAINER", ("spec-design",)),
        PlaybookCastMember("developer", "CONSUMER", ("python-clean-code",)),
        PlaybookCastMember("qa", "ARBITER", ("qa-gate-audit",)),
    ),
    "executive-council": (
        PlaybookCastMember("ceo", "ARBITER", ("portfolio-strategy",)),
        PlaybookCastMember("cto", "ARBITER", ("tech-radar",)),
        PlaybookCastMember("cfo", "CONSUMER", ("finops-audit",)),
        PlaybookCastMember("architect", "MAINTAINER", ("clean-arch-review",)),
    ),
}

BUILTIN_PLAYBOOK_PRESETS: dict[str, PlaybookDefinition] = {
    "feature-kickoff": PlaybookDefinition(
        name="feature-kickoff",
        description="Draft spec, test scenarios, and budget check before coding.",
        project_slugs=(),
        cast=(
            PlaybookCastMember("product_manager", "PROPOSER", ("prd-spec-authoring",)),
            PlaybookCastMember("architect", "MAINTAINER", ("spec-design",)),
            PlaybookCastMember("developer", "CONSUMER", ("python-clean-code",)),
            PlaybookCastMember("qa", "MAINTAINER", ("qa-gate-audit",)),
            PlaybookCastMember("cfo", "CONSUMER", ("finops-audit",)),
        ),
        goal_criterion="spec_approved_and_tests_passing",
        max_wall_minutes=15,
        max_rounds=3,
        max_cost_micro_usd=0,
        default_mode=PlaybookMode.SIMULATE,
    ),
    "cross-repo-evolution": PlaybookDefinition(
        name="cross-repo-evolution",
        description="Audit upstream evolution against downstream consumer repos.",
        project_slugs=(),
        cast=(
            PlaybookCastMember("cto", "ARBITER", ("cross-repo-governance",)),
            PlaybookCastMember("architect", "MAINTAINER", ("clean-arch-review",)),
            PlaybookCastMember("project_user_persona", "CONSUMER", ("ux-acceptance",)),
            PlaybookCastMember("tester", "PROPOSER", ("regression-repro",)),
        ),
        goal_criterion="consensus_reached",
        max_wall_minutes=20,
        max_rounds=3,
        max_cost_micro_usd=0,
        default_mode=PlaybookMode.SIMULATE,
    ),
    "overnight-quality-squad": PlaybookDefinition(
        name="overnight-quality-squad",
        description="Time-boxed local quality sweep capturing docstrings and coverage gaps.",
        project_slugs=(),
        cast=(
            PlaybookCastMember("pmo", "PROPOSER", ("wave-planning",)),
            PlaybookCastMember("doc_specialist", "CONSUMER", ("python-docstrings-fim",)),
            PlaybookCastMember("tester", "MAINTAINER", ("pytest-edge-cases",)),
            PlaybookCastMember("qa", "ARBITER", ("release-readiness",)),
        ),
        goal_criterion="all_scenarios_executed",
        max_wall_minutes=30,
        max_rounds=3,
        max_cost_micro_usd=0,
        default_mode=PlaybookMode.SIMULATE,
    ),
    "user-journey-stress": PlaybookDefinition(
        name="user-journey-stress",
        description="Simulate user persona journeys to uncover edge cases before implementation.",
        project_slugs=(),
        cast=(
            PlaybookCastMember("product_manager", "PROPOSER", ("ux-acceptance",)),
            PlaybookCastMember("project_user_persona", "CONSUMER", ("ux-acceptance",)),
            PlaybookCastMember("qa", "MAINTAINER", ("qa-gate-audit",)),
            PlaybookCastMember("developer", "ARBITER", ("safe-refactor",)),
        ),
        goal_criterion="spec_approved_and_tests_passing",
        max_wall_minutes=15,
        max_rounds=3,
        max_cost_micro_usd=0,
        default_mode=PlaybookMode.SIMULATE,
    ),
}


def list_playbook_preset_names() -> tuple[str, ...]:
    """Return built-in Playbook preset names in deterministic order."""
    return tuple(BUILTIN_PLAYBOOK_PRESETS.keys())


def get_playbook_preset(
    name: str,
    *,
    project_slugs: tuple[str, ...] = (),
) -> PlaybookDefinition:
    """Return a built-in Playbook preset optionally bound to `project_slugs`."""
    key = (name or "").strip().lower()
    if key not in BUILTIN_PLAYBOOK_PRESETS:
        available = ", ".join(list_playbook_preset_names())
        raise ValueError(f"Unknown playbook preset '{name}'. Available: {available}.")
    preset = BUILTIN_PLAYBOOK_PRESETS[key]
    if not project_slugs:
        return preset
    return PlaybookDefinition(
        name=preset.name,
        description=preset.description,
        project_slugs=tuple(s.strip() for s in project_slugs if s.strip()),
        cast=preset.cast,
        goal_criterion=preset.goal_criterion,
        max_wall_minutes=preset.max_wall_minutes,
        max_rounds=preset.max_rounds,
        max_cost_micro_usd=preset.max_cost_micro_usd,
        default_mode=preset.default_mode,
    )


def parse_duration_minutes(raw: str) -> int:
    """Parse a duration string (`15m`, `1h`, `90s`, or `20`) into integer minutes (`>= 1`)."""
    text = (raw or "").strip().lower()
    match = re.fullmatch(r"(\d+)\s*([smh]?)", text)
    if not match:
        raise ValueError(f"Invalid duration '{raw}'. Expected e.g. '15m', '1h', '90s', or '20'.")
    value = int(match.group(1))
    unit = match.group(2)
    if unit == "h":
        return max(1, value * 60)
    if unit == "s":
        return max(1, (value + 59) // 60)
    return max(1, value)


def evaluate_role_veto(
    role_id: str,
    veto_rules: Sequence[str],
    *,
    estimated_cost_micro_usd: int = 0,
    max_cost_micro_usd: int = 0,
    max_file_lines: int = 0,
    domain_import_violation: bool = False,
    has_test_scenarios: bool = True,
) -> str | None:
    """Evaluate deterministic Tier 0 role-based veto rules (returns reason or None)."""
    rules = {r.strip().lower() for r in veto_rules}
    if "budget_cap_exceeded" in rules and estimated_cost_micro_usd > max_cost_micro_usd:
        return (
            f"{role_id}: estimated cost {estimated_cost_micro_usd} micro_usd "
            f"exceeds cap {max_cost_micro_usd} micro_usd."
        )
    if "module_size_exceeded" in rules and max_file_lines > 450:
        return f"{role_id}: module has {max_file_lines} lines (limit: 450)."
    if "domain_purity_violation" in rules and domain_import_violation:
        return f"{role_id}: forbidden third-party or I/O import detected in domain/."
    if "missing_test_evidence" in rules and not has_test_scenarios:
        return f"{role_id}: missing test scenarios or verification evidence."
    return None


def validate_playbook_definition(raw: Mapping[str, Any]) -> PlaybookDefinition:
    """Validate a raw JSON/dict payload into a typed `PlaybookDefinition`."""
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("Playbook definition requires a non-empty 'name'.")
    raw_cast = raw.get("cast")
    if not isinstance(raw_cast, list) or not raw_cast:
        raise ValueError("Playbook definition requires a non-empty 'cast' list.")
    members: list[PlaybookCastMember] = []
    for idx, entry in enumerate(raw_cast):
        if not isinstance(entry, dict):
            raise ValueError(f"Playbook cast entry #{idx + 1} must be an object.")
        role_id = str(entry.get("role_id") or "").strip().lower()
        if not role_id:
            raise ValueError(f"Playbook cast entry #{idx + 1} requires 'role_id'.")
        seat = str(entry.get("council_seat") or "CONSUMER").strip().upper()
        skills_raw = entry.get("skill_refs", [])
        skills = (
            tuple(str(s).strip() for s in skills_raw if str(s).strip())
            if isinstance(skills_raw, list)
            else ()
        )
        members.append(
            PlaybookCastMember(
                role_id=role_id,
                council_seat=seat,
                skill_refs=skills,
                persona_slug=str(entry["persona_slug"]).strip()
                if entry.get("persona_slug")
                else None,
                cosmic_id=str(entry["cosmic_id"]).strip() if entry.get("cosmic_id") else None,
            )
        )
    slugs_raw = raw.get("project_slugs", [])
    slugs = (
        tuple(str(s).strip() for s in slugs_raw if str(s).strip())
        if isinstance(slugs_raw, list)
        else ()
    )
    mode_str = str(raw.get("default_mode") or PlaybookMode.SIMULATE.value).strip().lower()
    if mode_str not in (PlaybookMode.SIMULATE.value, PlaybookMode.STAGE.value):
        raise ValueError(f"Invalid playbook mode '{mode_str}'. Expected 'simulate' or 'stage'.")
    max_wall = int(raw.get("max_wall_minutes", 15))
    max_rounds = int(raw.get("max_rounds", 3))
    max_cost = int(raw.get("max_cost_micro_usd", 0))
    max_turns = int(raw.get("max_turns", 12))
    orch_str = str(
        raw.get("orchestration_mode") or PlaybookOrchestrationMode.STRUCTURED.value
    ).strip().lower()
    if orch_str not in (
        PlaybookOrchestrationMode.STRUCTURED.value,
        PlaybookOrchestrationMode.FREE_CHAT.value,
    ):
        raise ValueError(
            f"Invalid orchestration_mode '{orch_str}'. Expected 'structured' or 'free_chat'."
        )
    if max_wall < 1 or max_rounds < 1 or max_cost < 0 or max_turns < 1:
        raise ValueError(
            "Playbook bounds must have max_wall>=1, max_rounds>=1, max_turns>=1, max_cost>=0."
        )
    return PlaybookDefinition(
        name=name,
        description=str(raw.get("description") or "").strip(),
        project_slugs=slugs,
        cast=tuple(members),
        goal_criterion=str(raw.get("goal_criterion") or "consensus_reached").strip(),
        max_wall_minutes=max_wall,
        max_rounds=max_rounds,
        max_cost_micro_usd=max_cost,
        default_mode=PlaybookMode(mode_str),
        orchestration_mode=PlaybookOrchestrationMode(orch_str),
        max_turns=max_turns,
    )


def playbook_definition_to_dict(definition: PlaybookDefinition) -> dict[str, Any]:
    """Serialize a `PlaybookDefinition` to a JSON-compatible dictionary."""
    return {
        "name": definition.name,
        "description": definition.description,
        "project_slugs": list(definition.project_slugs),
        "goal_criterion": definition.goal_criterion,
        "max_wall_minutes": definition.max_wall_minutes,
        "max_rounds": definition.max_rounds,
        "max_cost_micro_usd": definition.max_cost_micro_usd,
        "default_mode": definition.default_mode.value,
        "orchestration_mode": definition.orchestration_mode.value,
        "max_turns": definition.max_turns,
        "cast": [
            {
                "role_id": m.role_id,
                "council_seat": m.council_seat,
                "skill_refs": list(m.skill_refs),
                "persona_slug": m.persona_slug,
                "cosmic_id": m.cosmic_id,
            }
            for m in definition.cast
        ],
    }


_KEYWORD_AFFINITY: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("budget", "cost", "usd", "finops", "price", "micro_usd"), ("cfo",)),
    (("spec", "arch", "domain", "adr", "layer", "module"), ("architect", "cto")),
    (("test", "bug", "qa", "verify", "scenario", "edge"), ("qa", "tester")),
    (
        ("user", "ux", "story", "journey", "customer", "flow"),
        ("project_user_persona", "product_manager"),
    ),
    (("code", "refactor", "fix", "patch", "implement"), ("developer", "doc_specialist")),
)


def detect_free_chat_convergence(summary: str) -> bool:
    """Return True when a free-chat message signals explicit `[CONSENSUS]` or `[DONE]`."""
    upper = (summary or "").upper()
    return "[CONSENSUS]" in upper or "[DONE]" in upper


def select_next_free_chat_speaker(
    cast: Sequence[PlaybookCastMember],
    *,
    last_speaker_role: str | None,
    last_summary: str,
    turn_counts: Mapping[str, int],
) -> PlaybookCastMember:
    """Choose the next speaker (`@mention` -> keyword affinity -> least-spoken, anti-monologue)."""
    if not cast:
        raise ValueError("Cannot select speaker from an empty cast.")
    if len(cast) == 1:
        return cast[0]

    candidates = [m for m in cast if m.role_id != last_speaker_role] or list(cast)
    low = (last_summary or "").lower()

    # Priority 1: explicit @role_id or @short_prefix mention
    for member in candidates:
        tokens = [f"@{member.role_id.lower()}"]
        if member.role_id in ROLE_COSMIC_DEFAULTS:
            tokens.append(f"@{ROLE_COSMIC_DEFAULTS[member.role_id][0].lower()}")
        if any(re.search(rf"{re.escape(tok)}\b", low) for tok in tokens):
            return member

    # Priority 2: topic keyword affinity
    for keywords, target_roles in _KEYWORD_AFFINITY:
        if any(kw in low for kw in keywords):
            for member in candidates:
                if member.role_id in target_roles:
                    return member

    # Priority 3: least-spoken member (deterministic tie-break by cast order)
    return min(candidates, key=lambda m: turn_counts.get(m.role_id, 0))
