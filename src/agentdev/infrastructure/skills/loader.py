"""Read-only `SKILL.md` discovery backed by `agentkit.prompts` (`project > global > builtin`)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentkit.prompts import (
    InMemoryPromptRegistry,
    ScopedPromptRegistry,
    SkillSpec,
    load_skill_markdown,
)

from agentdev.domain.personas import SkillMetadata

_VALID_SCOPES: tuple[str, ...] = ("project", "global", "builtin")
_NON_SLUG_CHARS_RE = re.compile(r"[^a-z0-9._-]+")


def _b(
    sid: str, title: str, desc: str, tt: tuple[str, ...] = (),
    tier: int = 2, chain: tuple[str, ...] = (), ctx: int = 4_096,
) -> SkillMetadata:
    return SkillMetadata(
        skill_id=sid, title=title, description=desc, source="builtin", source_path=f"builtin:{sid}",
        task_types=tt, recommended_max_tier=tier, override_llm_chain=chain, max_context_tokens=ctx,
    )


_BUILTIN_LIST: tuple[SkillMetadata, ...] = (
    _b("portfolio-strategy", "Portfolio Strategy", "Prioritize roadmap goals across repos.",
       ("context", "docs-draft"), 3),
    _b("release-go-no-go", "Release Go/No-Go", "Evaluate readiness, risks, and gate status.",
       ("context",), 2),
    _b("tech-radar", "Tech Radar", "Assess upgrades, dependencies, and cross-repo debt.",
       ("context", "docs-draft"), 3),
    _b("cross-repo-governance", "Cross-Repo Governance", "Align specs and breaking changes.",
       ("context", "docs-draft"), 3),
    _b("finops-audit", "FinOps Audit", "Audit integer micro_usd spend and tokens saved.",
       ("context",), 2),
    _b("budget-policy", "Budget Policy", "Enforce hard daily caps and tier ceilings.",
       ("context",), 2),
    _b("wave-planning", "Wave Planning", "Break milestones into small verifiable waves.",
       ("context", "docs-draft"), 2),
    _b("dependency-tracking", "Dependency Tracking", "Track upstream/downstream repo links.",
       ("context",), 1),
    _b("prd-spec-authoring", "PRD & Spec Authoring", "Draft executable specs and user stories.",
       ("docs-draft",), 2),
    _b("ux-acceptance", "UX Acceptance Criteria", "Capture user journeys and edge cases.",
       ("context", "docs-draft"), 2),
    _b("clean-arch-review", "Clean Architecture Review", "Check layer purity and <=450 line cap.",
       ("context", "docs-draft"), 3),
    _b("spec-design", "Executable Spec Design", "Author specs/0XX-*.md contracts.",
       ("docs-draft",), 3, ("gemini-t2-flash", "gemini-t3-pro")),
    _b("adr-authoring", "ADR Authoring", "Record concise trade-off decisions in ADRs.",
       ("docs-draft",), 2),
    _b("python-clean-code", "Python Clean Code", "Apply strict-typed minimal edits.",
       ("bugfix", "refactor"), 2),
    _b("safe-refactor", "Safe Refactor", "Unique SEARCH/REPLACE refactors behind gates.",
       ("refactor",), 2),
    _b("python-docstrings-fim", "Python Docstrings (Local FIM)",
       "Surgical docstrings using local llama-server FIM/chat only.",
       ("docstrings",), 1, ("tier:local",)),
    _b("lint-hygiene", "Lint Hygiene (Tier 0/1)", "Deterministic ruff fixes and formatting.",
       ("lint-fix",), 1, ("tier:local",)),
    _b("pytest-edge-cases", "Pytest Edge Cases", "Write symbol-scoped coverage tests.",
       ("coverage-tests",), 2),
    _b("regression-repro", "Regression Repro", "Build minimal failing tests before fixes.",
       ("coverage-tests", "bugfix"), 2),
    _b("qa-gate-audit", "QA Gate Audit", "Verify ruff, mypy, pytest, and coverage gates.",
       ("context", "coverage-tests"), 2),
    _b("release-readiness", "Release Readiness", "Check specs, docs, and security checklist.",
       ("context",), 2),
)
BUILTIN_SKILLS: dict[str, SkillMetadata] = {s.skill_id: s for s in _BUILTIN_LIST}


def _normalize_key(skill_id: str) -> str:
    return _NON_SLUG_CHARS_RE.sub("-", skill_id.strip().lower()).strip(".-_")


def _split_list(value: str) -> tuple[str, ...]:
    clean = value.strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    return tuple(p for item in clean.split(",") if (p := item.strip().strip('"').strip("'")))


def _meta_list(meta: Mapping[str, Any], key: str) -> tuple[str, ...]:
    raw = meta.get(key)
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return _split_list(raw) if isinstance(raw, str) else ()


def _meta_int(
    meta: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int | None = None
) -> int:
    try:
        value = int(str(meta.get(key, default)).strip())
    except ValueError:
        value = default
    value = max(minimum, value)
    return min(maximum, value) if maximum is not None else value


def _build_metadata(
    skill_id: str, description: str, body: str, task_types: tuple[str, ...],
    meta: Mapping[str, Any], *, source: str, source_path: str,
) -> SkillMetadata:
    clean_id = skill_id.strip()
    raw_title = meta.get("title")
    title = (
        raw_title.strip()
        if isinstance(raw_title, str) and raw_title.strip()
        else clean_id.replace("-", " ").title()
    )
    temp: float | None = None
    if raw_temp := str(meta.get("temperature", "")).strip():
        try:
            temp = float(raw_temp)
        except ValueError:
            temp = None
    return SkillMetadata(
        skill_id=clean_id, title=title, description=description.strip(), source=source,
        source_path=source_path, task_types=task_types,
        recommended_max_tier=_meta_int(meta, "recommended_max_tier", 2, 0, 3),
        override_llm_chain=_meta_list(meta, "override_llm_chain"),
        max_context_tokens=_meta_int(meta, "max_context_tokens", 4_096, 512),
        body_excerpt=body[:800],
        requires_vision=str(meta.get("requires_vision", "false")).strip().lower()
        in ("true", "1", "yes"),
        min_context_tokens=_meta_int(meta, "min_context_tokens", 0, 0),
        temperature=temp,
    )


def _parse_fallback_frontmatter(text: str) -> tuple[dict[str, str], str]:
    normalized = text.lstrip("\ufeff")
    if not normalized.startswith("---"):
        return {}, normalized
    lines = normalized.splitlines()
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), -1)
    if end_idx == -1:
        return {}, normalized
    meta: dict[str, str] = {}
    for raw in lines[1:end_idx]:
        if ":" not in raw or raw.strip().startswith("#"):
            continue
        key, val = raw.split(":", 1)
        meta[key.strip().lower()] = val.strip().strip('"').strip("'")
    return meta, "\n".join(lines[end_idx + 1 :]).strip()


def parse_skill_markdown(path: Path, *, source: str, fallback_id: str) -> SkillMetadata:
    """Parse `SKILL.md` via `agentkit.prompts.load_skill_markdown` with legacy fallback."""
    resolved_path = str(path.resolve())
    try:
        spec = load_skill_markdown(path, fallback_id=fallback_id)
    except ValueError:
        meta, body = _parse_fallback_frontmatter(path.read_text(encoding="utf-8-sig"))
        skill_id = meta.get("skill_id") or meta.get("name") or fallback_id
        title = meta.get("title") or skill_id.replace("-", " ").title()
        desc = meta.get("description") or meta.get("summary") or (
            body.splitlines()[0][:180] if body else title
        )
        return _build_metadata(
            skill_id, desc, body, _split_list(meta.get("task_types", "")), meta,
            source=source, source_path=resolved_path,
        )
    meta_ci = {str(k).lower(): v for k, v in spec.metadata.items()}
    return _build_metadata(
        spec.skill_id, spec.summary, spec.instructions, spec.task_types, meta_ci,
        source=source, source_path=resolved_path,
    )


class SkillLoader:
    """Resolve `SKILL.md` read-only via `ScopedPromptRegistry` (`project > global > builtin`)."""

    def __init__(self, global_skills_dir: Path | None = None) -> None:
        self._global_dir = global_skills_dir

    def _scan_dir(self, base_dir: Path | None, *, source: str) -> list[SkillMetadata]:
        if base_dir is None or not base_dir.is_dir():
            return []
        return [
            parse_skill_markdown(entry / "SKILL.md", source=source, fallback_id=entry.name)
            for entry in sorted(base_dir.iterdir(), key=lambda p: p.name.lower())
            if entry.is_dir() and (entry / "SKILL.md").is_file()
        ]

    def _build_scoped_registry(
        self, project_root: Path | None
    ) -> tuple[ScopedPromptRegistry, dict[tuple[str, str], SkillMetadata], list[SkillMetadata]]:
        project_dir = (project_root / ".agents" / "skills") if project_root is not None else None
        grouped = (
            ("project", self._scan_dir(project_dir, source="project")),
            ("global", self._scan_dir(self._global_dir, source="global")),
            ("builtin", list(BUILTIN_SKILLS.values())),
        )
        scopes: list[tuple[str, InMemoryPromptRegistry]] = []
        by_scope: dict[tuple[str, str], SkillMetadata] = {}
        all_items: list[SkillMetadata] = []
        for scope_name, items in grouped:
            reg = InMemoryPromptRegistry()
            for item in items:
                all_items.append(item)
                key = _normalize_key(item.skill_id) or "skill"
                if (scope_name, key) in by_scope:
                    continue
                by_scope[(scope_name, key)] = item
                reg.register_skill(
                    SkillSpec(
                        skill_id=key,
                        summary=item.description.strip() or item.title.strip() or key,
                        instructions=(
                            item.body_excerpt.strip() or item.description.strip() or item.title
                        ),
                        task_types=item.task_types,
                    )
                )
            scopes.append((scope_name, reg))
        return ScopedPromptRegistry(scopes), by_scope, all_items

    def discover(
        self, project_root: Path | None = None, *, include_shadowed: bool = False
    ) -> list[SkillMetadata]:
        """Discover skills across project, global, and built-in scopes (never copies files)."""
        scoped, by_scope, all_items = self._build_scoped_registry(project_root)
        if include_shadowed:
            return all_items
        return [
            by_scope[(scoped.resolve_skill_source(spec.skill_id)[0], spec.skill_id)]
            for spec in scoped.list_skills()
        ]

    def resolve(self, ref: str, *, project_root: Path | None = None) -> SkillMetadata | None:
        """Resolve a bare `skill_id` or namespaced ref (`project:id`, `global:id`, `builtin:id`)."""
        clean = (ref or "").strip()
        if not clean:
            return None
        origin_filter: str | None = None
        target_id = clean
        if ":" in clean:
            prefix, rest = clean.split(":", 1)
            norm_prefix = prefix.strip().lower()
            if norm_prefix not in _VALID_SCOPES:
                return None
            origin_filter, target_id = norm_prefix, rest.strip()
        target_key = _normalize_key(target_id)
        if not target_key:
            return None
        lookup = f"{origin_filter}:{target_key}" if origin_filter is not None else target_key
        scoped, by_scope, _ = self._build_scoped_registry(project_root)
        try:
            scope_name, spec = scoped.resolve_skill_source(lookup)
        except KeyError:
            return None
        return by_scope.get((scope_name, spec.skill_id))
