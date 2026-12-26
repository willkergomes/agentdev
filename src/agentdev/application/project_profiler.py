"""Smart repository profiler with Tier 0 extraction, LLM fallback, and auto-linking."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import ProjectORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_council import ProjectLinkRepository
from agentdev.infrastructure.llm.llama_server import LlamaServerClient
from agentdev.infrastructure.llm.safety import sanitize_for_cloud

from .project_signals import (
    RepoSignals,
    candidate_tokens,
    collect_repo_signals,
    normalize_token,
)

_VALID_RELATIONS = frozenset({"depends_on", "consumes_api", "shares_spec", "peer_consumer"})
_JSON_BLOCK_RE = re.compile(r"\{.*\}", flags=re.DOTALL)


@dataclass(frozen=True)
class ProjectProfileResult:
    """Outcome of profiling a repository and running bidirectional auto-linking."""

    project_slug: str
    toolchain: str
    package_name: str | None
    description: str
    purpose: str
    tech_stack: tuple[str, ...]
    links_created: tuple[str, ...]
    used_llm: bool


_PROFILE_RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "project_profile",
        "schema": {
            "type": "object",
            "properties": {
                "description": {"type": "string"},
                "purpose": {"type": "string"},
                "tech_stack": {"type": "array", "items": {"type": "string"}},
                "inferred_relations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "target_slug": {"type": "string"},
                            "relation": {"type": "string"},
                            "reason": {"type": "string"},
                        },
                        "required": ["target_slug", "relation"],
                    },
                },
            },
            "required": ["description", "purpose", "tech_stack"],
        },
    },
}


def _merge_llm_enrichment(
    signals: RepoSignals,
    project_slug: str,
    other_slugs: list[str],
    llm_client: LlamaServerClient,
    *,
    cloud_sanitize: bool,
) -> tuple[str, str, tuple[str, ...], list[tuple[str, str, str]], bool]:
    prompt = (
        "Analyze this software repository and reply ONLY with strict JSON:\n"
        '{"description": "...", "purpose": "...", "tech_stack": ["..."], '
        '"inferred_relations": [{"target_slug": "...", '
        '"relation": "depends_on|consumes_api|shares_spec|peer_consumer", "reason": "..."}]}\n\n'
        f"Slug: {project_slug}\n"
        f"Toolchain: {signals.toolchain}\n"
        f"Package: {signals.package_name or project_slug}\n"
        f"Detected stack: {', '.join(signals.tech_stack) or 'unknown'}\n"
        f"Other registered repos: {', '.join(other_slugs) or 'none'}\n"
        f"README excerpt:\n{signals.doc_text[:1200]}"
    )
    if cloud_sanitize:
        san = sanitize_for_cloud(prompt)
        if not san.allowed:
            return signals.description, signals.purpose, signals.tech_stack, [], False
        prompt = san.sanitized_text

    try:
        res = llm_client.chat(
            "You are a concise software architecture profiler returning strict JSON.",
            prompt,
            max_tokens=512,
            response_format=_PROFILE_RESPONSE_FORMAT,
        )
    except Exception:
        return signals.description, signals.purpose, signals.tech_stack, [], False

    if not res.ok or not res.text.strip():
        return signals.description, signals.purpose, signals.tech_stack, [], False

    match = _JSON_BLOCK_RE.search(res.text)
    if not match:
        return signals.description, signals.purpose, signals.tech_stack, [], False

    try:
        parsed: Any = json.loads(match.group(0))
    except ValueError:
        return signals.description, signals.purpose, signals.tech_stack, [], False
    if not isinstance(parsed, dict):
        return signals.description, signals.purpose, signals.tech_stack, [], False

    description = str(parsed.get("description") or "").strip() or signals.description
    purpose = str(parsed.get("purpose") or "").strip() or signals.purpose
    stack = list(signals.tech_stack)
    raw_stack = parsed.get("tech_stack")
    if isinstance(raw_stack, list):
        for item in raw_stack:
            label = str(item).strip()
            if label and label not in stack:
                stack.append(label)

    inferred: list[tuple[str, str, str]] = []
    valid_targets = set(other_slugs)
    raw_rels = parsed.get("inferred_relations")
    if isinstance(raw_rels, list):
        for entry in raw_rels:
            if not isinstance(entry, dict):
                continue
            target = str(entry.get("target_slug") or "").strip()
            rel = str(entry.get("relation") or "").strip()
            reason = str(entry.get("reason") or "inferred by LLM").strip()
            if target in valid_targets and rel in _VALID_RELATIONS:
                inferred.append((target, rel, reason[:160]))
    return description, purpose, tuple(stack), inferred, True


class ProjectProfilerService:
    """Profiles registered repos (Tier 0 + optional LLM) and auto-links dependencies."""

    def _try_add_link(
        self,
        session: Session,
        existing_pairs: set[tuple[int, int]],
        source: ProjectORM,
        target: ProjectORM,
        relation: str,
        notes: str,
    ) -> str | None:
        if source.id == target.id or (source.id, target.id) in existing_pairs:
            return None
        try:
            with session.begin_nested():
                ProjectLinkRepository(session).add_link(
                    source.id,
                    target.id,
                    relation,
                    notes=notes,
                )
        except IntegrityError:
            return None
        existing_pairs.add((source.id, target.id))
        return f"{source.slug} --[{relation}]--> {target.slug}"

    def _detect_relation(
        self,
        source_slug: str,
        source_signals: RepoSignals,
        target_slug: str,
        target_package: str | None,
        target_toolchain: str,
    ) -> tuple[str, str] | None:
        tokens = candidate_tokens(target_slug, target_package)
        has_ref = any(
            tok in source_signals.dep_tokens or tok in source_signals.import_tokens
            for tok in tokens
        )
        if has_ref:
            return ("depends_on", f"auto-detected: dependency/import reference to {target_slug}")
        src_norm = normalize_token(source_slug)
        tgt_norm = normalize_token(target_slug)
        if src_norm.startswith(f"{tgt_norm}-") or (
            source_signals.toolchain != target_toolchain and tgt_norm in source_signals.doc_text
        ):
            return ("shares_spec", f"auto-detected: shared family/spec with {target_slug}")
        return None

    def profile_project(
        self,
        session: Session,
        project: ProjectORM,
        *,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
    ) -> ProjectProfileResult:
        """Profile a single repository and create missing bidirectional `project_links`."""
        repo_root = Path(project.local_path)
        signals = (
            collect_repo_signals(repo_root, fallback_toolchain=project.toolchain)
            if repo_root.is_dir()
            else RepoSignals(
                toolchain=project.toolchain,
                package_name=project.package_name,
                description=project.description or "",
                purpose=project.purpose or "",
                tech_stack=(),
                dep_tokens=frozenset(),
                import_tokens=frozenset(),
                doc_text="",
            )
        )

        others = [p for p in ProjectRepository(session).list_all() if p.id != project.id]
        other_slugs = [p.slug for p in others]
        description = signals.description
        purpose = signals.purpose
        tech_stack = signals.tech_stack
        inferred_rels: list[tuple[str, str, str]] = []
        used_llm = False

        if llm_client is not None and repo_root.is_dir():
            description, purpose, tech_stack, inferred_rels, used_llm = _merge_llm_enrichment(
                signals,
                project.slug,
                other_slugs,
                llm_client,
                cloud_sanitize=cloud_sanitize,
            )

        project.toolchain = signals.toolchain
        project.package_name = signals.package_name or project.package_name
        project.description = description or None
        project.purpose = purpose or None
        project.tech_stack_json = json.dumps(list(tech_stack))
        project.profiled_at = datetime.now(UTC)
        session.flush()

        existing_pairs = {
            (lnk.source_project_id, lnk.target_project_id)
            for lnk in ProjectLinkRepository(session).list_links()
        }
        created: list[str] = []
        by_slug = {p.slug: p for p in others}

        for other in others:
            fwd = self._detect_relation(
                project.slug, signals, other.slug, other.package_name, other.toolchain
            )
            if fwd is not None and (
                label := self._try_add_link(session, existing_pairs, project, other, fwd[0], fwd[1])
            ):
                created.append(label)

            other_root = Path(other.local_path)
            if other_root.is_dir():
                other_sig = collect_repo_signals(other_root, fallback_toolchain=other.toolchain)
                rev = self._detect_relation(
                    other.slug, other_sig, project.slug, project.package_name, project.toolchain
                )
                if rev is not None and (
                    label := self._try_add_link(
                        session, existing_pairs, other, project, rev[0], rev[1]
                    )
                ):
                    created.append(label)

        for target_slug, relation, reason in inferred_rels:
            target = by_slug.get(target_slug)
            if target is not None and (
                label := self._try_add_link(
                    session, existing_pairs, project, target, relation, f"[LLM-inferred] {reason}"
                )
            ):
                created.append(label)

        return ProjectProfileResult(
            project_slug=project.slug,
            toolchain=project.toolchain,
            package_name=project.package_name,
            description=description,
            purpose=purpose,
            tech_stack=tech_stack,
            links_created=tuple(created),
            used_llm=used_llm,
        )

    def profile_all(
        self,
        session_factory: sessionmaker[Session],
        *,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
    ) -> list[ProjectProfileResult]:
        """Profile every registered repository with SQLite retry protection."""
        results: list[ProjectProfileResult] = []
        with session_factory() as session:
            slugs = [p.slug for p in ProjectRepository(session).list_all()]

        for slug in slugs:

            def _run_one(target_slug: str = slug) -> ProjectProfileResult | None:
                with session_factory() as session:
                    proj = ProjectRepository(session).get_by_slug(target_slug)
                    if proj is None:
                        return None
                    res = self.profile_project(
                        session, proj, llm_client=llm_client, cloud_sanitize=cloud_sanitize
                    )
                    session.commit()
                    return res

            outcome = run_with_sqlite_retry(_run_one)
            if outcome is not None:
                results.append(outcome)
        return results
