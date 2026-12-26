"""Prompt builders, JSON turn parsers, and deterministic fallbacks for Persona Councils."""

from __future__ import annotations

import json
import re
from typing import Any

from agentdev.domain.council import (
    CouncilPosition,
    CouncilStatus,
    CouncilTurnPayload,
    PersonaRole,
    ProjectContextPack,
    ProposedRepoAction,
)

_JSON_BLOCK_RE = re.compile(r"\{.*\}", flags=re.DOTALL)
_VALID_POSITIONS = {p.value for p in CouncilPosition}
_VALID_ACTION_TYPES = {"roadmap_update", "spec_draft", "goal_task"}


def action_to_task_type(action_type: str) -> str:
    """Map a proposed council action type to an executable `agentdev` task type."""
    if action_type in ("roadmap_update", "spec_draft"):
        return "docs-draft"
    return "refactor"


def parse_actions(raw_actions: Any, default_slug: str) -> tuple[ProposedRepoAction, ...]:
    """Parse and clamp a list of raw dict actions into `ProposedRepoAction` tuples."""
    if not isinstance(raw_actions, list):
        return ()
    parsed: list[ProposedRepoAction] = []
    for item in raw_actions:
        if not isinstance(item, dict):
            continue
        a_type = str(item.get("action_type") or "roadmap_update").strip().lower()
        if a_type not in _VALID_ACTION_TYPES:
            a_type = "roadmap_update"
        raw_tier = item.get("recommended_tier", 1)
        try:
            tier_val = max(0, min(3, int(raw_tier)))
        except (TypeError, ValueError):
            tier_val = 1
        parsed.append(
            ProposedRepoAction(
                project_slug=str(item.get("project_slug") or default_slug),
                action_type=a_type,
                target_path=str(item.get("target_path") or "docs/ROADMAP.md"),
                title=str(item.get("title") or "Proposed cross-project update"),
                rationale=str(item.get("rationale") or ""),
                recommended_tier=tier_val,
            )
        )
    return tuple(parsed)


def parse_turn_json(
    raw_text: str,
    *,
    role: PersonaRole,
    project_slug: str,
    fallback: CouncilTurnPayload,
) -> CouncilTurnPayload:
    """Extract a structured JSON turn payload, falling back cleanly if malformed."""
    match = _JSON_BLOCK_RE.search(raw_text)
    if not match:
        return fallback
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return fallback
    if not isinstance(data, dict):
        return fallback
    pos_raw = str(data.get("position") or fallback.position.value).upper().strip()
    pos = CouncilPosition(pos_raw) if pos_raw in _VALID_POSITIONS else fallback.position
    impacts_raw = data.get("impacts", [])
    breaking_raw = data.get("breaking_changes", [])
    conf_raw = data.get("confidence", fallback.confidence)
    try:
        confidence = max(0.0, min(1.0, float(conf_raw)))
    except (TypeError, ValueError):
        confidence = fallback.confidence
    actions = parse_actions(data.get("proposed_actions", []), project_slug)
    return CouncilTurnPayload(
        role=role,
        project_slug=project_slug,
        position=pos,
        summary=str(data.get("summary") or fallback.summary).strip(),
        impacts=tuple(str(x) for x in impacts_raw[:8]) if isinstance(impacts_raw, list) else (),
        breaking_changes=(
            tuple(str(x) for x in breaking_raw[:8]) if isinstance(breaking_raw, list) else ()
        ),
        proposed_actions=actions or fallback.proposed_actions,
        confidence=confidence,
    )


def build_deterministic_turn(
    *,
    role: PersonaRole,
    pack: ProjectContextPack,
    subject_slug: str,
    topic: str,
    prior_turns: list[CouncilTurnPayload],
) -> CouncilTurnPayload:
    """Build a deterministic Tier 0 persona turn grounded in real `ProjectContextPack` facts."""
    if role == PersonaRole.PROPOSER:
        imp_note = (
            f"Detected {len(pack.consumer_imports)} consumer import file(s)."
            if pack.consumer_imports
            else "No direct consumer imports scanned."
        )
        return CouncilTurnPayload(
            role=role,
            project_slug=pack.project_slug,
            position=CouncilPosition.SUPPORT,
            summary=f"Proposing '{topic}' for {subject_slug}. {imp_note}",
            impacts=(f"Affects {pack.project_slug} integration with {subject_slug}",),
            proposed_actions=(
                ProposedRepoAction(
                    project_slug=subject_slug,
                    action_type="roadmap_update",
                    target_path="docs/ROADMAP.md",
                    title=f"Plan: {topic}",
                    rationale=f"Requested by {pack.project_slug}.",
                    recommended_tier=1,
                ),
            ),
            confidence=0.75,
        )
    if role == PersonaRole.MAINTAINER:
        return CouncilTurnPayload(
            role=role,
            project_slug=pack.project_slug,
            position=CouncilPosition.SUPPORT,
            summary=(
                f"Evaluated '{topic}' against {pack.package_name} {pack.version}. "
                "Recommend scoping as an additive roadmap/spec milestone first."
            ),
            impacts=(f"Review public API compatibility for {pack.package_name}",),
            confidence=0.75,
        )
    if role == PersonaRole.CONSUMER:
        refs = ", ".join(pack.consumer_imports[:3]) or "no direct imports found"
        return CouncilTurnPayload(
            role=role,
            project_slug=pack.project_slug,
            position=CouncilPosition.SUPPORT,
            summary=f"Consumer audit on {pack.project_slug}: {refs}. Compatible if additive.",
            impacts=(f"Verify {pack.project_slug} tests after {subject_slug} changes",),
            confidence=0.7,
        )
    collected: list[ProposedRepoAction] = []
    for t in prior_turns:
        collected.extend(t.proposed_actions)
    if not collected:
        collected.append(
            ProposedRepoAction(
                project_slug=subject_slug,
                action_type="roadmap_update",
                target_path="docs/ROADMAP.md",
                title=f"Evaluate: {topic}",
                rationale="Synthesized by council arbiter.",
                recommended_tier=1,
            )
        )
    return CouncilTurnPayload(
        role=PersonaRole.ARBITER,
        project_slug=pack.project_slug,
        position=CouncilPosition.SYNTHESIS,
        summary=f"Synthesized {len(prior_turns)} persona turn(s) for '{topic}'.",
        proposed_actions=tuple(collected),
        confidence=0.8,
    )


def build_turn_prompt(
    *,
    role: PersonaRole,
    pack: ProjectContextPack,
    topic: str,
    objective: str,
    prior_turns: list[CouncilTurnPayload],
) -> str:
    """Build a compact structured-JSON prompt sized for local 8K models."""
    prior_lines = [
        f"- Turn {idx + 1} [{t.role.value} / {t.project_slug}] ({t.position.value}): {t.summary}"
        for idx, t in enumerate(prior_turns)
    ]
    prior_block = "\n".join(prior_lines) or "(none yet)"
    return (
        f"You are the {role.value} persona representing repository '{pack.project_slug}'.\n"
        f"Topic: {topic}\nObjective: {objective or topic}\n\n"
        f"Repository Context:\n{pack.to_prompt_block(max_chars=4200)}\n\n"
        f"Prior Turns:\n{prior_block}\n\n"
        "Respond ONLY with a valid JSON object matching:\n"
        '{"position":"SUPPORT|CONCERN|BLOCK|SYNTHESIS","summary":"1-3 sentences",'
        '"impacts":["..."],"breaking_changes":["..."],'
        '"proposed_actions":[{"project_slug":"...","action_type":'
        '"roadmap_update|spec_draft|goal_task","target_path":"...","title":"...",'
        '"rationale":"...","recommended_tier":1}],"confidence":0.8}'
    )


def render_synthesis_markdown(
    topic: str,
    status: CouncilStatus,
    turns: list[CouncilTurnPayload],
    actions: list[ProposedRepoAction],
    blocked_reason: str | None,
) -> str:
    """Render human-readable RFC/roadmap synthesis Markdown for a council session."""
    lines = [f"# Council Synthesis: {topic}", "", f"**Status:** `{status.value}`"]
    if blocked_reason:
        lines.append(f"**Blocked Reason:** {blocked_reason}")
    lines.extend(["", "## Persona Turns"])
    for idx, t in enumerate(turns, start=1):
        lines.append(
            f"{idx}. **{t.role.value} (`{t.project_slug}`) — {t.position.value}:** {t.summary}"
        )
    lines.extend(["", "## Proposed Actions"])
    if not actions:
        lines.append("- (no actions proposed)")
    for a in actions:
        lines.append(
            f"- **`{a.project_slug}`** [{a.action_type}, T{a.recommended_tier}] "
            f"`{a.target_path}` — {a.title}"
        )
    return "\n".join(lines).rstrip() + "\n"
