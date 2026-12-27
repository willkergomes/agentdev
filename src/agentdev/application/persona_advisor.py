"""Hybrid Tier 0 + optional LLM advisor recommending skills and LLM chains per role."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from agentdev.domain.personas import (
    PersonaProfile,
    SkillMetadata,
    get_persona_preset,
    resolve_effective_llm_chain,
)
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.db.repositories_personas import PersonaProfileRepository
from agentdev.infrastructure.llm import LlamaServerClient, sanitize_for_cloud
from agentdev.infrastructure.skills import SkillLoader


@dataclass(frozen=True)
class PersonaRecommendation:
    """Actionable skill and LLM-ladder recommendation for a role and optional project."""

    role_id: str
    project_slug: str | None
    effective_max_tier: int
    recommended_skills: tuple[SkillMetadata, ...]
    recommended_llm_chain: tuple[str, ...]
    rationale: str
    draft_skill_markdown: str | None = None


class PersonaAdvisorService:
    """Recommend optimal `SKILL.md` bindings and cost-minimizing LLM ladders."""

    def recommend(
        self,
        session: Session,
        role_id: str,
        *,
        project_slug: str | None = None,
        global_skills_dir: Path | None = None,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
    ) -> PersonaRecommendation:
        """Compute a deterministic Tier 0 recommendation with optional LLM draft `SKILL.md`."""
        role = self._load_role(session, role_id)
        project_root: Path | None = None
        project_max_tier = 3
        tech_stack = ""
        if project_slug:
            proj = ProjectRepository(session).get_by_slug(project_slug)
            if proj is None:
                raise ValueError(f"Unknown project slug '{project_slug}'.")
            project_root = Path(proj.local_path)
            project_max_tier = int(proj.max_tier_allowed)
            tech_stack = proj.tech_stack_json or ""

        loader = SkillLoader(global_skills_dir=global_skills_dir)
        resolved_skills: list[SkillMetadata] = []
        for ref in role.suggested_skills:
            found = loader.resolve(ref, project_root=project_root)
            if found is not None:
                resolved_skills.append(found)

        available_llms = LlmProfileCache.get_profiles(session)
        primary_skill = resolved_skills[0] if resolved_skills else None
        chain = resolve_effective_llm_chain(
            project_max_tier,
            role,
            primary_skill,
            available_profiles=available_llms,
        )
        effective_max = min(project_max_tier, int(role.max_tier))
        if primary_skill is not None:
            effective_max = min(effective_max, int(primary_skill.recommended_max_tier))

        rationale_parts = [
            f"Role '{role.role_id}' (max_tier=T{role.max_tier})",
            f"clamped by project_max_tier=T{project_max_tier}",
            f"-> effective_max=T{effective_max}.",
        ]
        if resolved_skills:
            origins = ", ".join(f"{s.skill_id}[{s.source}]" for s in resolved_skills)
            rationale_parts.append(f"Skills: {origins}.")
        if chain:
            rationale_parts.append(f"Recommended chain: {' -> '.join(chain)}.")
        else:
            rationale_parts.append(
                "No matching profile fits effective tier cap; fall back to Tier 0/local-llama."
            )

        draft_md: str | None = None
        if llm_client is not None:
            draft_md = self._draft_skill_with_llm(
                llm_client,
                role,
                project_slug=project_slug,
                tech_stack=tech_stack,
                effective_max_tier=effective_max,
                cloud_sanitize=cloud_sanitize,
            )

        return PersonaRecommendation(
            role_id=role.role_id,
            project_slug=project_slug,
            effective_max_tier=effective_max,
            recommended_skills=tuple(resolved_skills),
            recommended_llm_chain=chain,
            rationale=" ".join(rationale_parts),
            draft_skill_markdown=draft_md,
        )

    def _load_role(self, session: Session, role_id: str) -> PersonaProfile:
        persisted = PersonaProfileRepository(session).get_by_role_id(role_id)
        if persisted is not None:
            return persisted
        return get_persona_preset(role_id)

    def _draft_skill_with_llm(
        self,
        llm_client: LlamaServerClient,
        role: PersonaProfile,
        *,
        project_slug: str | None,
        tech_stack: str,
        effective_max_tier: int,
        cloud_sanitize: bool,
    ) -> str | None:
        system = (
            "Draft a concise SKILL.md with YAML frontmatter "
            "(skill_id, title, description, task_types, recommended_max_tier)."
        )
        user = (
            f"Role: {role.role_id} ({role.display_name})\n"
            f"Mission: {role.mission}\n"
            f"Project: {project_slug or 'generic'}\n"
            f"Stack: {tech_stack or 'unknown'}\n"
            f"Max Tier: {effective_max_tier}\n"
        )
        if cloud_sanitize:
            decision = sanitize_for_cloud(user)
            if not decision.allowed:
                return None
            user = decision.sanitized_text
        res = llm_client.chat(system, user, max_tokens=512)
        if not res.ok or not res.text.strip():
            return None
        return res.text.strip()
