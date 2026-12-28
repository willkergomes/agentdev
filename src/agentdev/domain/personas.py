"""Pure domain contracts, presets, and LLM chain resolution for worker roles & skills."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .cosmic_names import CosmicScale
from .llm_stacks import LlmProfileSpec
from .models import TierLevel

VALID_ROLE_ACTIONS: tuple[str, ...] = (
    "read_repo",
    "plan_goals",
    "draft_spec",
    "council_vote",
    "edit_worktree",
    "write_tests",
    "run_gates",
    "commit_worktree",
    "manage_runtime_env",
)
VALID_SKILL_SOURCES: tuple[str, ...] = ("project", "global", "builtin")
_READ_ONLY_ACTIONS: tuple[str, ...] = ("read_repo", "plan_goals", "draft_spec", "council_vote")
_CODE_MUTATE_ACTIONS: tuple[str, ...] = (
    "read_repo",
    "edit_worktree",
    "run_gates",
    "commit_worktree",
)
_VERIFY_ACTIONS: tuple[str, ...] = ("read_repo", "write_tests", "run_gates", "council_vote")


@dataclass(frozen=True)
class SkillMetadata:
    """Immutable metadata parsed from a read-only `SKILL.md` file or built-in preset."""

    skill_id: str
    title: str
    description: str
    source: str
    source_path: str
    task_types: tuple[str, ...] = ()
    recommended_max_tier: int = 2
    override_llm_chain: tuple[str, ...] = ()
    max_context_tokens: int = 4_096
    body_excerpt: str = ""
    requires_vision: bool = False
    min_context_tokens: int = 0
    temperature: float | None = None

    def __post_init__(self) -> None:
        if not self.skill_id.strip():
            raise ValueError("skill_id must be non-empty.")
        if self.source not in VALID_SKILL_SOURCES:
            valid = ", ".join(VALID_SKILL_SOURCES)
            raise ValueError(f"Unknown skill source '{self.source}'. Expected one of: {valid}.")
        if not (0 <= self.recommended_max_tier <= 3):
            raise ValueError("recommended_max_tier must be between 0 and 3.")


@dataclass(frozen=True)
class PersonaProfile:
    """Immutable role/persona specification decoupled from skills and LLM provider secrets."""

    role_id: str
    short_prefix: str
    display_name: str
    cosmic_scale: CosmicScale
    mission: str
    allowed_actions: tuple[str, ...]
    allowed_task_types: tuple[str, ...]
    suggested_skills: tuple[str, ...]
    default_llm_chain: tuple[str, ...]
    max_tier: int
    council_seat: str | None = None
    veto_rules: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.role_id.strip():
            raise ValueError("role_id must be non-empty.")
        if not self.short_prefix.strip():
            raise ValueError("short_prefix must be non-empty.")
        if not (0 <= self.max_tier <= 3):
            raise ValueError("max_tier must be between 0 and 3.")
        for action in self.allowed_actions:
            if action not in VALID_ROLE_ACTIONS:
                valid = ", ".join(VALID_ROLE_ACTIONS)
                raise ValueError(f"Unknown action '{action}'. Expected one of: {valid}.")


BUILTIN_PERSONA_PRESETS: dict[str, PersonaProfile] = {
    "ceo": PersonaProfile(
        role_id="ceo",
        short_prefix="ceo",
        display_name="Chief Executive Officer",
        cosmic_scale=CosmicScale.GALAXY,
        mission="Align portfolio priorities, strategic trade-offs, and release go/no-go calls.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "docs-draft", "pr-council"),
        suggested_skills=("portfolio-strategy", "release-go-no-go"),
        default_llm_chain=("gemini-t2-flash", "gemini-t3-pro"),
        max_tier=3,
        council_seat="ARBITER",
    ),
    "cto": PersonaProfile(
        role_id="cto",
        short_prefix="cto",
        display_name="Chief Technology Officer",
        cosmic_scale=CosmicScale.GALAXY,
        mission="Steer cross-repo technical evolution, standards, and architectural debt.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "docs-draft", "pr-council"),
        suggested_skills=("tech-radar", "cross-repo-governance"),
        default_llm_chain=("gemini-t2-flash", "gemini-t3-pro"),
        max_tier=3,
        council_seat="ARBITER",
        veto_rules=("cross_repo_contract_break",),
    ),
    "cfo": PersonaProfile(
        role_id="cfo",
        short_prefix="cfo",
        display_name="Chief Financial Officer",
        cosmic_scale=CosmicScale.GALAXY,
        mission="Enforce FinOps discipline in integer micro_usd, budgets, and tier ceilings.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context",),
        suggested_skills=("finops-audit", "budget-policy"),
        default_llm_chain=("gemini-t2-lite",),
        max_tier=2,
        council_seat="CONSUMER",
        veto_rules=("budget_cap_exceeded",),
    ),
    "pmo": PersonaProfile(
        role_id="pmo",
        short_prefix="pmo",
        display_name="Program Management Office",
        cosmic_scale=CosmicScale.PLANET,
        mission="Coordinate waves, cross-project dependencies, and SYNC_CONTEXT hygiene.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "docs-draft"),
        suggested_skills=("wave-planning", "dependency-tracking"),
        default_llm_chain=("tier:local", "gemini-t2-lite"),
        max_tier=2,
    ),
    "product_manager": PersonaProfile(
        role_id="product_manager",
        short_prefix="pm",
        display_name="Product Manager",
        cosmic_scale=CosmicScale.PLANET,
        mission="Shape user stories, acceptance criteria, and UX outcomes before code.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "docs-draft", "ui-discovery", "ui-audit"),
        suggested_skills=("prd-spec-authoring", "ux-acceptance"),
        default_llm_chain=("gemini-t2-lite", "gemini-t2-flash"),
        max_tier=2,
        council_seat="PROPOSER",
    ),
    "architect": PersonaProfile(
        role_id="architect",
        short_prefix="arch",
        display_name="Software Architect",
        cosmic_scale=CosmicScale.STAR,
        mission="Design ADRs, executable specs, clean boundaries, and module-size invariants.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "docs-draft", "arch-plan", "pr-diff-audit"),
        suggested_skills=("clean-arch-review", "spec-design", "adr-authoring"),
        default_llm_chain=("gemini-t2-flash", "gemini-t3-pro"),
        max_tier=3,
        council_seat="MAINTAINER",
        veto_rules=("module_size_exceeded", "domain_purity_violation"),
    ),
    "developer": PersonaProfile(
        role_id="developer",
        short_prefix="dev",
        display_name="Software Developer",
        cosmic_scale=CosmicScale.MOON,
        mission="Deliver clean, bounded bugfixes and refactors inside isolated git worktrees.",
        allowed_actions=_CODE_MUTATE_ACTIONS,
        allowed_task_types=("lint-fix", "docstrings", "bugfix", "refactor"),
        suggested_skills=("python-clean-code", "safe-refactor"),
        default_llm_chain=("tier:local", "gemini-t2-lite", "gemini-t2-flash"),
        max_tier=2,
    ),
    "doc_specialist": PersonaProfile(
        role_id="doc_specialist",
        short_prefix="doc",
        display_name="Documentation & Lint Specialist",
        cosmic_scale=CosmicScale.MOON,
        mission="Execute low-cost local docstrings, lint fixes, repo digests, and doc drafts.",
        allowed_actions=_CODE_MUTATE_ACTIONS,
        allowed_task_types=("context", "lint-fix", "docstrings", "docs-draft"),
        suggested_skills=("python-docstrings-fim", "lint-hygiene"),
        default_llm_chain=("tier:local",),
        max_tier=1,
    ),
    "tester": PersonaProfile(
        role_id="tester",
        short_prefix="tst",
        display_name="Test Engineer",
        cosmic_scale=CosmicScale.COMET,
        mission="Write targeted coverage tests, edge-case checks, and bug reproductions.",
        allowed_actions=_VERIFY_ACTIONS,
        allowed_task_types=("coverage-tests", "ui-audit", "qa-verify"),
        suggested_skills=("pytest-edge-cases", "regression-repro"),
        default_llm_chain=("tier:local", "gemini-t2-lite"),
        max_tier=2,
    ),
    "qa": PersonaProfile(
        role_id="qa",
        short_prefix="qa",
        display_name="Quality Assurance Lead",
        cosmic_scale=CosmicScale.BLACK_HOLE,
        mission="Block releases lacking test evidence, lint cleanliness, or scenario coverage.",
        allowed_actions=_VERIFY_ACTIONS,
        allowed_task_types=("context", "coverage-tests", "ui-discovery", "ui-audit", "qa-verify"),
        suggested_skills=("qa-gate-audit", "release-readiness"),
        default_llm_chain=("tier:local", "gemini-t2-lite"),
        max_tier=2,
        council_seat="MAINTAINER",
        veto_rules=("missing_test_evidence",),
    ),
    "designer": PersonaProfile(
        role_id="designer",
        short_prefix="ux",
        display_name="UI/UX Designer",
        cosmic_scale=CosmicScale.STAR,
        mission=(
            "Audit live UI layouts, responsiveness, contrast, and brand/UX consistency "
            "via Playwright captures and VLM visual inspection."
        ),
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "ui-discovery", "ui-audit", "docs-draft"),
        suggested_skills=("ui-visual-audit-playwright", "ux-acceptance"),
        default_llm_chain=("tier:local-vision", "gemini-t2-flash"),
        max_tier=2,
        council_seat="PROPOSER",
    ),
    "project_user_persona": PersonaProfile(
        role_id="project_user_persona",
        short_prefix="usr",
        display_name="Project User Persona",
        cosmic_scale=CosmicScale.COMET,
        mission="Represent an end-user or API consumer defined by the project playbook.",
        allowed_actions=_READ_ONLY_ACTIONS,
        allowed_task_types=("context", "ui-audit"),
        suggested_skills=("ux-acceptance",),
        default_llm_chain=("tier:local", "gemini-t2-lite"),
        max_tier=2,
        council_seat="CONSUMER",
    ),
    "devops": PersonaProfile(
        role_id="devops",
        short_prefix="ops",
        display_name="DevOps & Runtime Engineer",
        cosmic_scale=CosmicScale.PLANET,
        mission=(
            "Discover project runtime topology, manage ephemeral environments, "
            "and verify health/fingerprints."
        ),
        allowed_actions=("read_repo", "manage_runtime_env", "run_gates", "council_vote"),
        allowed_task_types=(
            "context", "env-discover", "env-up", "env-down", "llm-up", "llm-down", "ui-discovery",
        ),
        suggested_skills=("env-lifecycle-ops",),
        default_llm_chain=("tier:local", "gemini-t2-lite"),
        max_tier=2,
        council_seat="MAINTAINER",
    ),
}


def list_persona_preset_ids() -> tuple[str, ...]:
    """Return built-in role preset IDs in deterministic order."""
    return tuple(BUILTIN_PERSONA_PRESETS.keys())


def get_persona_preset(role_id: str) -> PersonaProfile:
    """Return the built-in `PersonaProfile` for `role_id`, raising ValueError if unknown."""
    key = (role_id or "").strip().lower()
    if key not in BUILTIN_PERSONA_PRESETS:
        available = ", ".join(list_persona_preset_ids())
        raise ValueError(f"Unknown persona preset '{role_id}'. Available: {available}.")
    return BUILTIN_PERSONA_PRESETS[key]


def is_action_allowed(role: PersonaProfile, action: str) -> bool:
    """Return True when `action` is permitted by the role's Least-Privilege policy."""
    return action in role.allowed_actions


def _infer_profile_tier(
    profile_ref: str,
    tier_by_id: dict[str, int],
) -> int:
    key = profile_ref.strip().lower()
    if key in tier_by_id:
        return tier_by_id[key]
    if key in ("tier:local", "tier:local-vision"):
        return 1
    if key == "tier:t2":
        return 2
    if key == "tier:t3":
        return 3
    if key.startswith(("tier0", "t0", "deterministic")):
        return 0
    if "t3" in key or "frontier" in key or "pro" in key:
        return 3
    if "t2" in key or "gemini" in key or "openrouter" in key or "groq" in key:
        return 2
    return 1


def match_profile_selector(
    selector: str,
    profiles: Sequence[LlmProfileSpec],
) -> LlmProfileSpec | None:
    """Match an exact `profile_id` or semantic tier selector against enabled profiles."""
    key = (selector or "").strip().lower()
    if not key:
        return None
    enabled = [p for p in profiles if p.enabled]
    for profile in enabled:
        if profile.profile_id.strip().lower() == key:
            return profile
    if key == "tier:local":
        cands = [p for p in enabled if p.tier == TierLevel.LOCAL]
    elif key == "tier:local-vision":
        cands = [
            p
            for p in enabled
            if p.tier == TierLevel.LOCAL
            and (p.requires_vision or bool(p.local_runtime and p.local_runtime.mmproj_path))
        ]
    elif key == "tier:t2":
        cands = [p for p in enabled if p.tier == TierLevel.CLOUD_FREE]
    elif key == "tier:t3":
        cands = [p for p in enabled if p.tier == TierLevel.FRONTIER]
    else:
        return None
    if not cands:
        return None
    return min(cands, key=lambda p: (int(p.priority), p.profile_id.lower()))


def resolve_effective_llm_chain(
    project_max_tier: int,
    role: PersonaProfile,
    skill: SkillMetadata | None = None,
    *,
    available_profiles: Sequence[LlmProfileSpec] | None = None,
) -> tuple[str, ...]:
    """Compute `intersect(project_max_tier, role.max_tier, skill.override or role.chain)`."""
    effective_max = min(int(project_max_tier), int(role.max_tier))
    if skill is not None:
        effective_max = min(effective_max, int(skill.recommended_max_tier))

    raw_chain = (
        skill.override_llm_chain
        if (skill is not None and skill.override_llm_chain)
        else role.default_llm_chain
    )
    tier_by_id = {
        p.profile_id.strip().lower(): int(p.tier)
        for p in (available_profiles or ())
        if p.enabled
    }
    return tuple(
        ref for ref in raw_chain if _infer_profile_tier(ref, tier_by_id) <= effective_max
    )
