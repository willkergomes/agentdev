"""Read-only loader injecting target repo `AGENTS.md` and `SKILL.md` rules into prompts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from agentdev.domain.personas import SkillMetadata
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.skills.loader import SkillLoader

_BRANCH_PATTERN_RE = re.compile(
    r"(?im)(?:^|\n)\s*(?:[-*]\s*)?(?:\*\*)?branch\s+pattern(?:\*\*)?\s*:\s*(?:\*\*)?\s*`?([^\s`\r\n,;]+)`?"
)
_SOURCE_PRIORITY: dict[str, int] = {"project": 0, "global": 1, "builtin": 2}


@dataclass(frozen=True)
class ProjectRulesBundle:
    """Bounded project rules (`AGENTS.md`) and matched `SKILL.md` context for a task."""

    agents_excerpt: str
    skill_id: str | None
    skill_excerpt: str
    branch_pattern: str
    combined_prompt_block: str


def extract_branch_pattern_from_agents(agents_text: str) -> str:
    """Extract `Branch pattern: <pattern>` (optional backticks) case-insensitively."""
    match = _BRANCH_PATTERN_RE.search(agents_text or "")
    return match.group(1).strip().strip("`") if match else ""


def resolve_branch_pattern(repo_root: Path, runtime_env_json: str | None = None) -> str:
    """Resolve branch pattern from `ProjectRuntimeEnv` first, then `<repo_root>/AGENTS.md`."""
    env = ProjectRuntimeEnv.from_json(runtime_env_json)
    if env.branch_pattern.strip():
        return env.branch_pattern.strip()
    agents_path = repo_root / "AGENTS.md"
    if not agents_path.is_file():
        return ""
    try:
        return extract_branch_pattern_from_agents(agents_path.read_text(encoding="utf-8-sig"))
    except OSError:
        return ""


def _resolve_skill(
    loader: SkillLoader,
    repo_root: Path,
    *,
    task_type: str,
    skill_id: str | None,
) -> SkillMetadata | None:
    if skill_id and skill_id.strip():
        resolved = loader.resolve(skill_id.strip(), project_root=repo_root)
        if resolved is not None:
            return resolved
    t_key = task_type.strip().lower()
    if not t_key:
        return None
    matches = [
        s
        for s in loader.discover(project_root=repo_root)
        if any(tt.strip().lower() == t_key for tt in s.task_types)
    ]
    if not matches:
        return None
    matches.sort(key=lambda s: (_SOURCE_PRIORITY.get(s.source, 3), s.skill_id.lower()))
    return matches[0]


def _cap_text(text: str, limit: int) -> str:
    cleaned = text.strip()
    if limit <= 0 or len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    return cleaned[: limit - 3].rstrip() + "..."


def load_project_rules(
    repo_root: Path,
    *,
    task_type: str,
    skill_id: str | None = None,
    global_skills_dir: Path | None = None,
    max_chars: int = 3_600,
) -> ProjectRulesBundle:
    """Load read-only `AGENTS.md` and `SKILL.md` rules bounded to `max_chars`."""
    root = repo_root.resolve()
    agents_text = ""
    agents_path = root / "AGENTS.md"
    if agents_path.is_file():
        try:
            agents_text = agents_path.read_text(encoding="utf-8-sig").strip()
        except OSError:
            agents_text = ""

    branch_pattern = extract_branch_pattern_from_agents(agents_text)
    loader = SkillLoader(global_skills_dir=global_skills_dir)
    skill = _resolve_skill(loader, root, task_type=task_type, skill_id=skill_id)

    skill_id_out = skill.skill_id if skill is not None else None
    skill_excerpt = ""
    if skill is not None:
        parts = [skill.description.strip(), skill.body_excerpt.strip()]
        skill_excerpt = "\n".join(p for p in parts if p)

    half_budget = max(400, max_chars // 2)
    agents_excerpt = _cap_text(agents_text, half_budget)
    skill_excerpt_capped = _cap_text(skill_excerpt, half_budget)

    sections: list[str] = []
    if agents_excerpt:
        sections.append(f"## Project Rules (AGENTS.md)\n{agents_excerpt}")
    if skill_id_out and skill_excerpt_capped:
        sections.append(f"## Active Skill ({skill_id_out})\n{skill_excerpt_capped}")
    combined = _cap_text("\n\n".join(sections), max_chars)

    return ProjectRulesBundle(
        agents_excerpt=agents_excerpt,
        skill_id=skill_id_out,
        skill_excerpt=skill_excerpt_capped,
        branch_pattern=branch_pattern,
        combined_prompt_block=combined,
    )
