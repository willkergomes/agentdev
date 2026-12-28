"""Read-only `SKILL.md` discovery with deterministic `project > global > builtin` precedence."""

from __future__ import annotations

from pathlib import Path

from agentdev.domain.personas import SkillMetadata


def _b(
    skill_id: str,
    title: str,
    description: str,
    *,
    task_types: tuple[str, ...] = (),
    recommended_max_tier: int = 2,
    override_llm_chain: tuple[str, ...] = (),
    max_context_tokens: int = 4_096,
) -> SkillMetadata:
    return SkillMetadata(
        skill_id=skill_id,
        title=title,
        description=description,
        source="builtin",
        source_path=f"builtin:{skill_id}",
        task_types=task_types,
        recommended_max_tier=recommended_max_tier,
        override_llm_chain=override_llm_chain,
        max_context_tokens=max_context_tokens,
    )


BUILTIN_SKILLS: dict[str, SkillMetadata] = {
    "portfolio-strategy": _b(
        "portfolio-strategy", "Portfolio Strategy", "Prioritize roadmap goals across repos.",
        task_types=("context", "docs-draft"), recommended_max_tier=3,
    ),
    "release-go-no-go": _b(
        "release-go-no-go", "Release Go/No-Go", "Evaluate readiness, risks, and gate status.",
        task_types=("context",), recommended_max_tier=2,
    ),
    "tech-radar": _b(
        "tech-radar", "Tech Radar", "Assess upgrades, dependencies, and cross-repo debt.",
        task_types=("context", "docs-draft"), recommended_max_tier=3,
    ),
    "cross-repo-governance": _b(
        "cross-repo-governance", "Cross-Repo Governance", "Align specs and breaking changes.",
        task_types=("context", "docs-draft"), recommended_max_tier=3,
    ),
    "finops-audit": _b(
        "finops-audit", "FinOps Audit", "Audit integer micro_usd spend and tokens saved.",
        task_types=("context",), recommended_max_tier=2,
    ),
    "budget-policy": _b(
        "budget-policy", "Budget Policy", "Enforce hard daily caps and tier ceilings.",
        task_types=("context",), recommended_max_tier=2,
    ),
    "wave-planning": _b(
        "wave-planning", "Wave Planning", "Break milestones into small verifiable waves.",
        task_types=("context", "docs-draft"), recommended_max_tier=2,
    ),
    "dependency-tracking": _b(
        "dependency-tracking", "Dependency Tracking", "Track upstream/downstream repo links.",
        task_types=("context",), recommended_max_tier=1,
    ),
    "prd-spec-authoring": _b(
        "prd-spec-authoring", "PRD & Spec Authoring", "Draft executable specs and user stories.",
        task_types=("docs-draft",), recommended_max_tier=2,
    ),
    "ux-acceptance": _b(
        "ux-acceptance", "UX Acceptance Criteria", "Capture user journeys and edge cases.",
        task_types=("context", "docs-draft"), recommended_max_tier=2,
    ),
    "clean-arch-review": _b(
        "clean-arch-review", "Clean Architecture Review", "Check layer purity and <=450 line cap.",
        task_types=("context", "docs-draft"), recommended_max_tier=3,
    ),
    "spec-design": _b(
        "spec-design", "Executable Spec Design", "Author specs/0XX-*.md contracts.",
        task_types=("docs-draft",), recommended_max_tier=3,
        override_llm_chain=("gemini-t2-flash", "gemini-t3-pro"),
    ),
    "adr-authoring": _b(
        "adr-authoring", "ADR Authoring", "Record concise trade-off decisions in ADRs.",
        task_types=("docs-draft",), recommended_max_tier=2,
    ),
    "python-clean-code": _b(
        "python-clean-code", "Python Clean Code", "Apply strict-typed minimal edits.",
        task_types=("bugfix", "refactor"), recommended_max_tier=2,
    ),
    "safe-refactor": _b(
        "safe-refactor", "Safe Refactor", "Unique SEARCH/REPLACE refactors behind gates.",
        task_types=("refactor",), recommended_max_tier=2,
    ),
    "python-docstrings-fim": _b(
        "python-docstrings-fim", "Python Docstrings (Local FIM)",
        "Surgical docstrings using local llama-server FIM/chat only.",
        task_types=("docstrings",), recommended_max_tier=1,
        override_llm_chain=("local-llama",),
    ),
    "lint-hygiene": _b(
        "lint-hygiene", "Lint Hygiene (Tier 0/1)", "Deterministic ruff fixes and formatting.",
        task_types=("lint-fix",), recommended_max_tier=1,
        override_llm_chain=("local-llama",),
    ),
    "pytest-edge-cases": _b(
        "pytest-edge-cases", "Pytest Edge Cases", "Write symbol-scoped coverage tests.",
        task_types=("coverage-tests",), recommended_max_tier=2,
    ),
    "regression-repro": _b(
        "regression-repro", "Regression Repro", "Build minimal failing tests before fixes.",
        task_types=("coverage-tests", "bugfix"), recommended_max_tier=2,
    ),
    "qa-gate-audit": _b(
        "qa-gate-audit", "QA Gate Audit", "Verify ruff, mypy, pytest, and coverage gates.",
        task_types=("context", "coverage-tests"), recommended_max_tier=2,
    ),
    "release-readiness": _b(
        "release-readiness", "Release Readiness", "Check specs, docs, and security checklist.",
        task_types=("context",), recommended_max_tier=2,
    ),
}


def _split_list(value: str) -> tuple[str, ...]:
    clean = value.strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    return tuple(
        item.strip().strip('"').strip("'")
        for item in clean.split(",")
        if item.strip().strip('"').strip("'")
    )


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    normalized = text.lstrip("\ufeff")
    if not normalized.startswith("---"):
        return {}, normalized
    lines = normalized.splitlines()
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx == -1:
        return {}, normalized
    meta: dict[str, str] = {}
    for raw in lines[1:end_idx]:
        if ":" not in raw or raw.strip().startswith("#"):
            continue
        key, val = raw.split(":", 1)
        meta[key.strip().lower()] = val.strip().strip('"').strip("'")
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def parse_skill_markdown(
    path: Path,
    *,
    source: str,
    fallback_id: str,
) -> SkillMetadata:
    """Parse a `SKILL.md` file with `utf-8-sig` and zero external YAML dependencies."""
    raw = path.read_text(encoding="utf-8-sig")
    meta, body = _parse_frontmatter(raw)
    skill_id = meta.get("skill_id") or meta.get("name") or fallback_id
    title = meta.get("title") or skill_id.replace("-", " ").title()
    description = meta.get("description") or (body.splitlines()[0][:180] if body else title)
    raw_tier = meta.get("recommended_max_tier", "2")
    try:
        max_tier = max(0, min(3, int(raw_tier)))
    except ValueError:
        max_tier = 2
    raw_ctx = meta.get("max_context_tokens", "4096")
    try:
        max_ctx = max(512, int(raw_ctx))
    except ValueError:
        max_ctx = 4_096
    raw_min_ctx = meta.get("min_context_tokens", "0")
    try:
        min_ctx = max(0, int(raw_min_ctx))
    except ValueError:
        min_ctx = 0
    raw_vision = meta.get("requires_vision", "false").strip().lower()
    requires_vision = raw_vision in ("true", "1", "yes")
    raw_temp = meta.get("temperature", "").strip()
    temp: float | None = None
    if raw_temp:
        try:
            temp = float(raw_temp)
        except ValueError:
            temp = None
    return SkillMetadata(
        skill_id=skill_id.strip(),
        title=title.strip(),
        description=description.strip(),
        source=source,
        source_path=str(path.resolve()),
        task_types=_split_list(meta.get("task_types", "")),
        recommended_max_tier=max_tier,
        override_llm_chain=_split_list(meta.get("override_llm_chain", "")),
        max_context_tokens=max_ctx,
        body_excerpt=body[:800],
        requires_vision=requires_vision,
        min_context_tokens=min_ctx,
        temperature=temp,
    )


class SkillLoader:
    """Resolve `SKILL.md` files read-only (`project > global > builtin`, zero copying)."""

    def __init__(self, global_skills_dir: Path | None = None) -> None:
        self._global_dir = global_skills_dir

    def _scan_dir(self, base_dir: Path | None, *, source: str) -> list[SkillMetadata]:
        if base_dir is None or not base_dir.is_dir():
            return []
        found: list[SkillMetadata] = []
        for entry in sorted(base_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir():
                continue
            skill_file = entry / "SKILL.md"
            if skill_file.is_file():
                found.append(
                    parse_skill_markdown(skill_file, source=source, fallback_id=entry.name)
                )
        return found

    def discover(
        self,
        project_root: Path | None = None,
        *,
        include_shadowed: bool = False,
    ) -> list[SkillMetadata]:
        """Discover skills across project, global, and built-in scopes (never copies files)."""
        project_dir = (project_root / ".agents" / "skills") if project_root is not None else None
        all_items: list[SkillMetadata] = [
            *self._scan_dir(project_dir, source="project"),
            *self._scan_dir(self._global_dir, source="global"),
            *BUILTIN_SKILLS.values(),
        ]
        if include_shadowed:
            return all_items
        seen: dict[str, SkillMetadata] = {}
        for item in all_items:
            key = item.skill_id.strip().lower()
            if key not in seen:
                seen[key] = item
        return sorted(seen.values(), key=lambda s: s.skill_id.lower())

    def resolve(
        self,
        ref: str,
        *,
        project_root: Path | None = None,
    ) -> SkillMetadata | None:
        """Resolve a bare `skill_id` or namespaced ref (`project:id`, `global:id`, `builtin:id`)."""
        clean = (ref or "").strip()
        if not clean:
            return None
        origin_filter: str | None = None
        target_id = clean
        if ":" in clean:
            prefix, rest = clean.split(":", 1)
            if prefix.strip().lower() in ("project", "global", "builtin"):
                origin_filter = prefix.strip().lower()
                target_id = rest.strip()
        target_key = target_id.lower()
        for item in self.discover(project_root=project_root, include_shadowed=True):
            if origin_filter is not None and item.source != origin_filter:
                continue
            if item.skill_id.strip().lower() == target_key:
                return item
        return None
