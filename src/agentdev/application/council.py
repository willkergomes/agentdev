"""Structured cross-project Persona Council orchestration service."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.council import (
    CouncilDeliveryMode,
    CouncilStatus,
    CouncilTurnPayload,
    PersonaRole,
    ProjectContextPack,
    ProposedRepoAction,
    evaluate_council_outcome,
)
from agentdev.domain.models import TaskState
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
    """Runs bounded, structured cross-project Persona Councils with HITL defaults."""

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
    ) -> CouncilSessionORM:
        """Execute a bounded Persona Council session and persist all turns in SQLite."""
        effective_max_turns = max(2, min(max_turns, 8))
        with self._session_factory() as session:
            p_repo = ProjectRepository(session)
            initiator = p_repo.get_by_slug(initiator_slug)
            subject = p_repo.get_by_slug(subject_slug)
            if initiator is None:
                raise ValueError(f"Unknown initiator project '{initiator_slug}'.")
            if subject is None:
                raise ValueError(f"Unknown subject project '{subject_slug}'.")

            peers = self._resolve_peers(session, initiator, subject, consult_slugs)
            subject_pack = self._packer.pack(Path(subject.local_path), project_slug=subject.slug)
            packs: dict[str, ProjectContextPack] = {subject.slug: subject_pack}
            for repo in (initiator, *peers):
                if repo.slug not in packs:
                    packs[repo.slug] = self._packer.pack(
                        Path(repo.local_path),
                        project_slug=repo.slug,
                        subject_package=subject_pack.package_name,
                    )

            c_repo = CouncilRepository(session)
            sess_row = c_repo.create_session(
                initiator_project_id=initiator.id,
                subject_project_id=subject.id,
                topic=topic,
                objective=objective or topic,
                delivery_mode=delivery_mode.value,
                tier=0 if llm_client is None else tier,
                model="tier0-deterministic" if llm_client is None else model,
                max_turns=effective_max_turns,
            )

            plan: list[tuple[PersonaRole, ProjectORM]] = [
                (PersonaRole.PROPOSER, initiator),
                (PersonaRole.MAINTAINER, subject),
            ]
            for peer in peers:
                if len(plan) >= effective_max_turns - 1:
                    break
                plan.append((PersonaRole.CONSUMER, peer))
            plan.append((PersonaRole.ARBITER, subject))

            turns: list[CouncilTurnPayload] = []
            total_tokens = 0
            safety_blocked: str | None = None

            for turn_no, (role, proj) in enumerate(plan, start=1):
                pack = packs[proj.slug]
                fallback = build_deterministic_turn(
                    role=role,
                    pack=pack,
                    subject_slug=subject.slug,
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
                                f"Cloud safety gate rejected turn {turn_no}: "
                                f"{san.rejection_reason}"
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
                        project_slug=proj.slug,
                        fallback=fallback,
                    )
                else:
                    payload = fallback

                turns.append(payload)
                c_repo.add_message(
                    session_id=sess_row.id,
                    turn_no=turn_no,
                    speaker_project_id=proj.id,
                    persona_role=role.value,
                    position=payload.position.value,
                    summary=payload.summary,
                    structured_payload_json=json.dumps(asdict(payload), default=str),
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                )
                if self._logger is not None:
                    msg_line = (
                        f"[turn {turn_no}] {role.value}({proj.slug}) "
                        f"{payload.position.value}: {payload.summary}"
                    )
                    self._logger.log_worker(f"council-{sess_row.id}", msg_line)

            actions = self._collect_actions(turns)
            blocked_reason: str | None
            if safety_blocked is not None:
                status = CouncilStatus.BLOCKED_HUMAN
                blocked_reason = safety_blocked
            else:
                status, blocked_reason = evaluate_council_outcome(
                    turns, delivery_mode=delivery_mode
                )

            sess_row.total_tokens = total_tokens
            sess_row.proposed_actions_json = json.dumps([asdict(a) for a in actions])
            sess_row.synthesis_markdown = render_synthesis_markdown(
                topic, status, turns, actions, blocked_reason
            )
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

    def apply_session(
        self,
        session_id: int,
        *,
        mode: CouncilDeliveryMode = CouncilDeliveryMode.ENQUEUE_PLANNED,
    ) -> list[int]:
        """Explicitly materialize a council session's proposed actions into queued goals."""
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
