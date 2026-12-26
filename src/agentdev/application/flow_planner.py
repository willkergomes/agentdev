"""Deterministic Tier 0 and optional LLM planner for declarative cross-project flows."""

from __future__ import annotations

import json
import re
from pathlib import Path

from sqlalchemy.orm import Session

from agentdev.domain.flows import (
    FlowDefinition,
    FlowStepKind,
    FlowStepSpec,
    flow_definition_to_dict,
    validate_flow_definition,
)
from agentdev.infrastructure.db.models import ProjectORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_council import ProjectLinkRepository
from agentdev.infrastructure.llm.llama_server import LlamaServerClient
from agentdev.infrastructure.llm.safety import sanitize_for_cloud

from .context_packer import CrossProjectContextPacker

_JSON_BLOCK_RE = re.compile(r"\{.*\}", flags=re.DOTALL)


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return cleaned[:48] or "cross-project-flow"


def _ensure_hitl_gate(definition: FlowDefinition) -> FlowDefinition:
    """Guarantee a `HITL_GATE` appears before any `ENQUEUE_GOAL` step."""
    steps = list(definition.steps)
    has_hitl = any(s.kind == FlowStepKind.HITL_GATE for s in steps)
    if has_hitl:
        return definition
    insert_at = next(
        (idx for idx, s in enumerate(steps) if s.kind == FlowStepKind.ENQUEUE_GOAL),
        len(steps),
    )
    gate = FlowStepSpec(
        step_id="hitl_approval",
        kind=FlowStepKind.HITL_GATE,
        params={"message": "Review Council synthesis before materializing goals."},
    )
    steps.insert(insert_at, gate)
    return FlowDefinition(
        name=definition.name,
        description=definition.description,
        steps=tuple(steps),
    )


class FlowPlannerService:
    """Proposes validated `FlowDefinition` pipelines from project links and contexts."""

    def __init__(self, *, packer: CrossProjectContextPacker | None = None) -> None:
        self._packer = packer or CrossProjectContextPacker()

    def _resolve_projects(
        self,
        session: Session,
        initiator_slug: str,
        subject_slug: str,
        consult_slugs: tuple[str, ...],
    ) -> tuple[ProjectORM, ProjectORM, list[ProjectORM]]:
        p_repo = ProjectRepository(session)
        initiator = p_repo.get_by_slug(initiator_slug)
        subject = p_repo.get_by_slug(subject_slug)
        if initiator is None:
            raise ValueError(f"Unknown initiator project '{initiator_slug}'.")
        if subject is None:
            raise ValueError(f"Unknown subject project '{subject_slug}'.")

        peers: list[ProjectORM] = []
        seen = {initiator.id, subject.id}
        if consult_slugs:
            for slug in consult_slugs:
                peer = p_repo.get_by_slug(slug)
                if peer is not None and peer.id not in seen:
                    peers.append(peer)
                    seen.add(peer.id)
        else:
            for link in ProjectLinkRepository(session).find_consumers_of(subject.id):
                if link.source_project_id in seen:
                    continue
                peer = session.get(ProjectORM, link.source_project_id)
                if peer is not None:
                    peers.append(peer)
                    seen.add(peer.id)
        return initiator, subject, peers

    def propose_deterministic(
        self,
        session: Session,
        *,
        initiator_slug: str,
        subject_slug: str,
        objective: str = "",
        consult_slugs: tuple[str, ...] = (),
        require_hitl: bool = True,
        include_ripple: bool = True,
        delivery_mode: str = "propose_only",
    ) -> FlowDefinition:
        """Build a guaranteed-valid baseline cross-project flow from `project_links`."""
        initiator, subject, peers = self._resolve_projects(
            session, initiator_slug, subject_slug, consult_slugs
        )
        subject_pack = self._packer.pack(Path(subject.local_path), project_slug=subject.slug)
        topic = objective.strip() or f"Evolve {subject.slug} for {initiator.slug}"

        steps: list[FlowStepSpec] = [
            FlowStepSpec(
                step_id=f"pack_{_slugify(subject.slug)}",
                kind=FlowStepKind.CONTEXT,
                params={"project_slug": subject.slug},
            ),
            FlowStepSpec(
                step_id=f"pack_{_slugify(initiator.slug)}",
                kind=FlowStepKind.CONTEXT,
                params={
                    "project_slug": initiator.slug,
                    "subject_package": subject_pack.package_name,
                },
            ),
        ]
        for peer in peers:
            steps.append(
                FlowStepSpec(
                    step_id=f"pack_{_slugify(peer.slug)}",
                    kind=FlowStepKind.CONTEXT,
                    params={
                        "project_slug": peer.slug,
                        "subject_package": subject_pack.package_name,
                    },
                )
            )

        steps.append(
            FlowStepSpec(
                step_id="council_review",
                kind=FlowStepKind.COUNCIL,
                params={
                    "initiator_slug": initiator.slug,
                    "subject_slug": subject.slug,
                    "consult_slugs": [p.slug for p in peers],
                    "topic": topic[:120],
                    "objective": objective.strip() or topic,
                    "delivery_mode": delivery_mode,
                    "max_turns": 4,
                },
            )
        )

        if require_hitl:
            steps.append(
                FlowStepSpec(
                    step_id="human_signoff",
                    kind=FlowStepKind.HITL_GATE,
                    params={
                        "message": (
                            f"Review Council synthesis for {subject.slug}, "
                            "then resume to enqueue planned goals."
                        )
                    },
                )
            )

        steps.append(
            FlowStepSpec(
                step_id="enqueue_goals",
                kind=FlowStepKind.ENQUEUE_GOAL,
                params={"from_council": True, "mode": "enqueue_planned"},
            )
        )

        if include_ripple:
            for consumer in (initiator, *peers):
                steps.append(
                    FlowStepSpec(
                        step_id=f"ripple_{_slugify(consumer.slug)}",
                        kind=FlowStepKind.RIPPLE_TEST,
                        params={"project_slug": consumer.slug, "dry_run": True},
                    )
                )

        return FlowDefinition(
            name=_slugify(f"evolve-{subject.slug}"),
            description=(
                f"Cross-project flow initiated by {initiator.slug} for {subject.slug}"
                + (f" consulting {', '.join(p.slug for p in peers)}." if peers else ".")
            ),
            steps=tuple(steps),
        )

    def propose_with_llm(
        self,
        session: Session,
        llm_client: LlamaServerClient,
        *,
        initiator_slug: str,
        subject_slug: str,
        objective: str = "",
        consult_slugs: tuple[str, ...] = (),
        require_hitl: bool = True,
        include_ripple: bool = True,
        cloud_sanitize: bool = False,
    ) -> FlowDefinition:
        """Refine a deterministic baseline flow using an LLM, falling back safely on error."""
        effective_objective = objective
        if cloud_sanitize and objective:
            obj_san = sanitize_for_cloud(objective)
            if not obj_san.allowed:
                return self.propose_deterministic(
                    session,
                    initiator_slug=initiator_slug,
                    subject_slug=subject_slug,
                    objective="",
                    consult_slugs=consult_slugs,
                    require_hitl=require_hitl,
                    include_ripple=include_ripple,
                )
            effective_objective = obj_san.sanitized_text

        baseline = self.propose_deterministic(
            session,
            initiator_slug=initiator_slug,
            subject_slug=subject_slug,
            objective=effective_objective,
            consult_slugs=consult_slugs,
            require_hitl=require_hitl,
            include_ripple=include_ripple,
        )
        initiator, subject, peers = self._resolve_projects(
            session, initiator_slug, subject_slug, consult_slugs
        )
        subj_pack = self._packer.pack(Path(subject.local_path), project_slug=subject.slug)
        context_lines = [
            f"- {subject.slug} ({subj_pack.package_name} {subj_pack.version})",
        ]
        for consumer in (initiator, *peers):
            c_pack = self._packer.pack(
                Path(consumer.local_path),
                project_slug=consumer.slug,
                subject_package=subj_pack.package_name,
            )
            refs = ", ".join(c_pack.consumer_imports[:5]) or "none detected"
            context_lines.append(
                f"- {consumer.slug} ({c_pack.package_name} {c_pack.version}) imports: {refs}"
            )

        baseline_json = json.dumps(flow_definition_to_dict(baseline), indent=2)
        prompt = (
            f"Design a safe cross-project agentdev flow JSON.\n"
            f"Objective: {effective_objective or baseline.description}\n\n"
            f"Repositories:\n" + "\n".join(context_lines) + "\n\n"
            f"Valid step kinds: CONTEXT, COUNCIL, HITL_GATE, ENQUEUE_GOAL, RIPPLE_TEST.\n"
            f"Baseline flow:\n{baseline_json[:2800]}\n\n"
            "Return ONLY a valid JSON object with keys: name, description, steps."
        )
        if cloud_sanitize:
            san = sanitize_for_cloud(prompt)
            if not san.allowed:
                return baseline
            prompt = san.sanitized_text

        res = llm_client.chat(
            system_prompt="Return ONLY strict JSON matching the FlowDefinition schema.",
            user_prompt=prompt,
            max_tokens=1024,
            temperature=0.2,
            response_format={"type": "json_object"},
        )
        if not res.ok:
            return baseline

        match = _JSON_BLOCK_RE.search(res.text)
        if not match:
            return baseline
        try:
            data = json.loads(match.group(0))
            if not isinstance(data, dict):
                return baseline
            proposed = validate_flow_definition(data)
        except (json.JSONDecodeError, ValueError):
            return baseline

        if require_hitl:
            proposed = _ensure_hitl_gate(proposed)
        return proposed
