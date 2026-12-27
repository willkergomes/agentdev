"""Structured cross-project Persona Council orchestration service."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.council import (
    CouncilDeliveryMode,
    CouncilPosition,
    CouncilStatus,
    CouncilTurnPayload,
    PersonaRole,
    ProjectContextPack,
    ProposedRepoAction,
    evaluate_council_outcome,
)
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset
from agentdev.domain.playbooks import evaluate_role_veto
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import ProjectORM
from agentdev.infrastructure.db.models_council import CouncilSessionORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_council import (
    CouncilRepository,
    ProjectLinkRepository,
)
from agentdev.infrastructure.db.repositories_personas import PersonaProfileRepository
from agentdev.infrastructure.llm.llama_server import LlamaServerClient
from agentdev.infrastructure.llm.safety import sanitize_for_cloud
from agentdev.infrastructure.logging_store import ExecutionLogger

from .context_packer import CrossProjectContextPacker
from .council_prompts import (
    action_to_task_type,
    build_deterministic_turn,
    build_turn_prompt,
    parse_actions,
    parse_turn_json,
    render_synthesis_markdown,
)


def _materialize_actions(
    session: Session,
    actions: list[ProposedRepoAction],
    *,
    mode: CouncilDeliveryMode,
) -> list[int]:
    task_state = (
        TaskState.READY.value
        if mode == CouncilDeliveryMode.ENQUEUE_READY
        else TaskState.PLANNED.value
    )
    proj_repo = ProjectRepository(session)
    goal_repo = GoalRepository(session)
    task_repo = TaskRepository(session)
    created_goal_ids: list[int] = []
    for action in actions:
        proj = proj_repo.get_by_slug(action.project_slug)
        if proj is None:
            continue
        t_type = action_to_task_type(action.action_type)
        goal = goal_repo.create(
            project_id=proj.id,
            title=action.title[:250],
            goal_type=t_type,
            branch_group_slug="council",
            base_branch=proj.default_branch,
            push_and_pr=False,
        )
        task_repo.create(
            goal_id=goal.id,
            project_id=proj.id,
            task_type=t_type,
            target_path=action.target_path,
            state=task_state,
            priority=100,
        )
        goal.status = task_state
        created_goal_ids.append(goal.id)
    return created_goal_ids


class PersonaCouncilService:
    """Runs bounded, structured cross-project Persona Councils with short SQLite tx."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        logs_dir: Path | None = None,
        packer: CrossProjectContextPacker | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._logger = ExecutionLogger(logs_dir) if logs_dir is not None else None
        self._packer = packer or CrossProjectContextPacker()

    def run_council(
        self,
        *,
        initiator_slug: str,
        subject_slug: str,
        topic: str,
        objective: str = "",
        consult_slugs: tuple[str, ...] = (),
        delivery_mode: CouncilDeliveryMode = CouncilDeliveryMode.PROPOSE_ONLY,
        max_turns: int = 4,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
        tier: int = 1,
        model: str = "local-model",
        seat_roles: Mapping[PersonaRole, str] | None = None,
        max_cost_micro_usd: int = 0,
        estimated_cost_micro_usd: int = 0,
        has_test_scenarios: bool = True,
        max_file_lines: int = 0,
        domain_import_violation: bool = False,
    ) -> CouncilSessionORM:
        """Execute a bounded Persona Council keeping DB locks strictly short-lived."""
        effective_max_turns = max(2, min(max_turns, 8))

        # Transaction 1: read participating projects & create session row, then release lock.
        def _init_session() -> tuple[
            int,
            tuple[int, str, str],
            tuple[int, str, str],
            list[tuple[int, str, str]],
        ]:
            with self._session_factory() as session:
                p_repo = ProjectRepository(session)
                initiator = p_repo.get_by_slug(initiator_slug)
                subject = p_repo.get_by_slug(subject_slug)
                if initiator is None:
                    raise ValueError(f"Unknown initiator project '{initiator_slug}'.")
                if subject is None:
                    raise ValueError(f"Unknown subject project '{subject_slug}'.")
                peers = self._resolve_peers(session, initiator, subject, consult_slugs)
                sess_row = CouncilRepository(session).create_session(
                    initiator_project_id=initiator.id,
                    subject_project_id=subject.id,
                    topic=topic,
                    objective=objective or topic,
                    delivery_mode=delivery_mode.value,
                    tier=0 if llm_client is None else tier,
                    model="tier0-deterministic" if llm_client is None else model,
                    max_turns=effective_max_turns,
                )
                session.commit()
                return (
                    sess_row.id,
                    (initiator.id, initiator.slug, initiator.local_path),
                    (subject.id, subject.slug, subject.local_path),
                    [(p.id, p.slug, p.local_path) for p in peers],
                )

        session_id, init_ref, subj_ref, peer_refs = run_with_sqlite_retry(_init_session)

        # Pack Tier 0 contexts outside any DB transaction.
        subject_pack = self._packer.pack(Path(subj_ref[2]), project_slug=subj_ref[1])
        packs: dict[str, ProjectContextPack] = {subj_ref[1]: subject_pack}
        for _pid, slug, local_path in (init_ref, *peer_refs):
            if slug not in packs:
                packs[slug] = self._packer.pack(
                    Path(local_path),
                    project_slug=slug,
                    subject_package=subject_pack.package_name,
                )

        plan: list[tuple[PersonaRole, tuple[int, str, str]]] = [
            (PersonaRole.PROPOSER, init_ref),
            (PersonaRole.MAINTAINER, subj_ref),
        ]
        for peer_ref in peer_refs:
            if len(plan) >= effective_max_turns - 1:
                break
            plan.append((PersonaRole.CONSUMER, peer_ref))
        plan.append((PersonaRole.ARBITER, subj_ref))

        turns: list[CouncilTurnPayload] = []
        total_tokens = 0
        safety_blocked: str | None = None

        # Turn loop: ZERO open DB session during LLM network calls.
        for turn_no, (role, (proj_id, proj_slug, _proj_path)) in enumerate(plan, start=1):
            pack = packs[proj_slug]
            fallback = build_deterministic_turn(
                role=role,
                pack=pack,
                subject_slug=subj_ref[1],
                topic=topic,
                prior_turns=turns,
            )
            tokens_in = 0
            tokens_out = 0
            if llm_client is not None:
                prompt = build_turn_prompt(
                    role=role,
                    pack=pack,
                    topic=topic,
                    objective=objective or topic,
                    prior_turns=turns,
                )
                if cloud_sanitize:
                    san = sanitize_for_cloud(prompt)
                    if not san.allowed:
                        safety_blocked = (
                            f"Cloud safety gate rejected turn {turn_no}: {san.rejection_reason}"
                        )
                        break
                    prompt = san.sanitized_text
                res = llm_client.chat(
                    system_prompt="Return ONLY strict JSON for the persona council turn.",
                    user_prompt=prompt,
                    max_tokens=768,
                    temperature=0.2,
                )
                tokens_in = res.input_tokens
                tokens_out = res.output_tokens
                total_tokens += tokens_in + tokens_out
                payload = parse_turn_json(
                    res.text,
                    role=role,
                    project_slug=proj_slug,
                    fallback=fallback,
                )
            else:
                payload = fallback

            assigned_role = seat_roles.get(role) if seat_roles else None
            if assigned_role:
                with self._session_factory() as session:
                    profile = PersonaProfileRepository(session).get_by_role_id(assigned_role)
                if profile is None:
                    profile = get_persona_preset(assigned_role)
                veto_reason = evaluate_role_veto(
                    profile.role_id,
                    profile.veto_rules,
                    estimated_cost_micro_usd=estimated_cost_micro_usd,
                    max_cost_micro_usd=max_cost_micro_usd,
                    max_file_lines=max_file_lines,
                    domain_import_violation=domain_import_violation,
                    has_test_scenarios=has_test_scenarios,
                )
                if veto_reason is not None:
                    payload = replace(
                        payload,
                        position=CouncilPosition.BLOCK,
                        summary=f"[{profile.role_id} VETO] {veto_reason}",
                    )
                elif not payload.summary.startswith(f"[{profile.role_id}]"):
                    payload = replace(payload, summary=f"[{profile.role_id}] {payload.summary}")

            turns.append(payload)

            def _save_turn(
                *,
                _turn_no: int = turn_no,
                _proj_id: int = proj_id,
                _role: PersonaRole = role,
                _payload: CouncilTurnPayload = payload,
                _tin: int = tokens_in,
                _tout: int = tokens_out,
            ) -> None:
                with self._session_factory() as session:
                    CouncilRepository(session).add_message(
                        session_id=session_id,
                        turn_no=_turn_no,
                        speaker_project_id=_proj_id,
                        persona_role=_role.value,
                        position=_payload.position.value,
                        summary=_payload.summary,
                        structured_payload_json=json.dumps(asdict(_payload), default=str),
                        tokens_in=_tin,
                        tokens_out=_tout,
                    )
                    session.commit()

            run_with_sqlite_retry(_save_turn)

            if self._logger is not None:
                msg_line = (
                    f"[turn {turn_no}] {role.value}({proj_slug}) "
                    f"{payload.position.value}: {payload.summary}"
                )
                self._logger.log_worker(f"council-{session_id}", msg_line)

        actions = self._collect_actions(turns)
        blocked_reason: str | None
        if safety_blocked is not None:
            status = CouncilStatus.BLOCKED_HUMAN
            blocked_reason = safety_blocked
        else:
            status, blocked_reason = evaluate_council_outcome(
                turns, delivery_mode=delivery_mode
            )

        synthesis = render_synthesis_markdown(topic, status, turns, actions, blocked_reason)

        # Final short transaction: persist synthesis, status, and optional materialized goals.
        def _finalize() -> CouncilSessionORM:
            with self._session_factory() as session:
                sess_row = CouncilRepository(session).get_session(session_id)
                assert sess_row is not None
                sess_row.total_tokens = total_tokens
                sess_row.proposed_actions_json = json.dumps([asdict(a) for a in actions])
                sess_row.synthesis_markdown = synthesis
                sess_row.finished_at = datetime.now(UTC)
                if (
                    status == CouncilStatus.CONSENSUS
                    and delivery_mode != CouncilDeliveryMode.PROPOSE_ONLY
                ):
                    _materialize_actions(session, actions, mode=delivery_mode)
                    sess_row.status = CouncilStatus.APPLIED.value
                else:
                    sess_row.status = status.value
                session.commit()
                return sess_row

        return run_with_sqlite_retry(_finalize)

    def apply_session(
        self,
        session_id: int,
        *,
        mode: CouncilDeliveryMode = CouncilDeliveryMode.ENQUEUE_PLANNED,
    ) -> list[int]:
        """Explicitly materialize a council session's proposed actions into queued goals."""

        def _apply() -> list[int]:
            with self._session_factory() as session:
                sess_row = CouncilRepository(session).get_session(session_id)
                if sess_row is None:
                    raise ValueError(f"Council session #{session_id} not found.")
                raw = json.loads(sess_row.proposed_actions_json or "[]")
                actions = list(parse_actions(raw, ""))
                created = _materialize_actions(session, actions, mode=mode)
                sess_row.status = CouncilStatus.APPLIED.value
                session.commit()
                return created

        return run_with_sqlite_retry(_apply)

    def _resolve_peers(
        self,
        session: Session,
        initiator: ProjectORM,
        subject: ProjectORM,
        consult_slugs: tuple[str, ...],
    ) -> list[ProjectORM]:
        p_repo = ProjectRepository(session)
        peers: list[ProjectORM] = []
        seen = {initiator.id, subject.id}
        if consult_slugs:
            for slug in consult_slugs:
                peer = p_repo.get_by_slug(slug)
                if peer is not None and peer.id not in seen:
                    peers.append(peer)
                    seen.add(peer.id)
            return peers
        for link in ProjectLinkRepository(session).find_consumers_of(subject.id):
            if link.source_project_id in seen:
                continue
            peer = session.get(ProjectORM, link.source_project_id)
            if peer is not None:
                peers.append(peer)
                seen.add(peer.id)
        return peers

    @staticmethod
    def _collect_actions(turns: list[CouncilTurnPayload]) -> list[ProposedRepoAction]:
        arbiter_actions: list[ProposedRepoAction] = []
        other_actions: list[ProposedRepoAction] = []
        for turn in turns:
            if turn.role == PersonaRole.ARBITER:
                arbiter_actions.extend(turn.proposed_actions)
            else:
                other_actions.extend(turn.proposed_actions)
        return arbiter_actions or other_actions
