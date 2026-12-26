"""Pure domain contracts and policy rules for cross-project Persona Councils."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class ProjectRelation(StrEnum):
    """Directed relationship between two registered repositories."""

    DEPENDS_ON = "depends_on"
    CONSUMES_API = "consumes_api"
    SHARES_SPEC = "shares_spec"
    PEER_CONSUMER = "peer_consumer"


class PersonaRole(StrEnum):
    """Structured persona role assigned to a repository in a council session."""

    PROPOSER = "PROPOSER"
    MAINTAINER = "MAINTAINER"
    CONSUMER = "CONSUMER"
    ARBITER = "ARBITER"


class CouncilPosition(StrEnum):
    """Explicit stance emitted by a persona turn."""

    SUPPORT = "SUPPORT"
    CONCERN = "CONCERN"
    BLOCK = "BLOCK"
    SYNTHESIS = "SYNTHESIS"


class CouncilDeliveryMode(StrEnum):
    """Parameterized delivery action after a council reaches consensus."""

    PROPOSE_ONLY = "propose_only"
    ENQUEUE_PLANNED = "enqueue_planned"
    ENQUEUE_READY = "enqueue_ready"


class CouncilStatus(StrEnum):
    """Lifecycle state of a cross-project council session."""

    RUNNING = "RUNNING"
    CONSENSUS = "CONSENSUS"
    BLOCKED_HUMAN = "BLOCKED_HUMAN"
    APPLIED = "APPLIED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class ProjectContextPack:
    """Compact Tier 0 context digest extracted from a repository (fits 8K local models)."""

    project_slug: str
    package_name: str
    version: str
    dependencies: tuple[str, ...]
    sync_summary: str
    roadmap_summary: str
    public_symbols: str
    consumer_imports: tuple[str, ...] = ()

    def to_prompt_block(self, max_chars: int = 5500) -> str:
        """Render a bounded, LLM-friendly summary block for a single repository."""
        deps = ", ".join(self.dependencies[:15]) or "(none)"
        imports = ", ".join(self.consumer_imports[:15]) or "(none detected)"
        lines = [
            f"### Repo: {self.project_slug} ({self.package_name} {self.version})",
            f"Dependencies: {deps}",
            f"Consumer imports of subject: {imports}",
        ]
        if self.sync_summary:
            lines.append(f"SYNC_CONTEXT excerpt:\n{self.sync_summary.strip()}")
        if self.roadmap_summary:
            lines.append(f"ROADMAP excerpt:\n{self.roadmap_summary.strip()}")
        if self.public_symbols:
            lines.append(f"Public AST symbols:\n{self.public_symbols.strip()}")
        rendered = "\n".join(lines)
        if len(rendered) > max_chars:
            return rendered[: max_chars - 18] + "\n...[truncated]"
        return rendered


@dataclass(frozen=True)
class ProposedRepoAction:
    """Actionable change proposed by the council for a specific repository."""

    project_slug: str
    action_type: str
    target_path: str
    title: str
    rationale: str
    recommended_tier: int = 1


@dataclass(frozen=True)
class CouncilTurnPayload:
    """Structured output of a single persona turn."""

    role: PersonaRole
    project_slug: str
    position: CouncilPosition
    summary: str
    impacts: tuple[str, ...] = ()
    breaking_changes: tuple[str, ...] = ()
    proposed_actions: tuple[ProposedRepoAction, ...] = ()
    confidence: float = 0.7


@dataclass(frozen=True)
class CouncilDecision:
    """Final evaluated decision of a council session."""

    status: CouncilStatus
    synthesis_markdown: str
    proposed_actions: tuple[ProposedRepoAction, ...]
    blocked_reason: str | None = None


def evaluate_council_outcome(
    turns: Sequence[CouncilTurnPayload],
    *,
    delivery_mode: CouncilDeliveryMode,
) -> tuple[CouncilStatus, str | None]:
    """Enforce HITL safety: any BLOCK or breaking change forces `BLOCKED_HUMAN`."""
    _ = delivery_mode
    block_reasons: list[str] = []
    for turn in turns:
        if turn.position == CouncilPosition.BLOCK:
            block_reasons.append(f"{turn.project_slug} ({turn.role.value}) blocked: {turn.summary}")
        elif turn.breaking_changes:
            joined = "; ".join(turn.breaking_changes[:3])
            block_reasons.append(
                f"{turn.project_slug} ({turn.role.value}) reported breaking changes: {joined}"
            )
    if block_reasons:
        return CouncilStatus.BLOCKED_HUMAN, " | ".join(block_reasons)
    return CouncilStatus.CONSENSUS, None
