"""Autonomous bounded Playbook Simulation Room runner (`agentdev playbook`)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.cosmic_names import generate_cosmic_worker_id
from agentdev.domain.council import ProjectContextPack
from agentdev.domain.models import TaskState
from agentdev.domain.personas import (
    PersonaProfile,
    get_persona_preset,
    resolve_effective_llm_chain,
)
from agentdev.domain.playbooks import (
    CapturedScenario,
    PlaybookCastMember,
    PlaybookDefinition,
    PlaybookMode,
    PlaybookOrchestrationMode,
    PlaybookRunStatus,
    PlaybookStopReason,
    evaluate_role_veto,
    playbook_definition_to_dict,
    validate_playbook_definition,
)
from agentdev.infrastructure.config import load_json_utf8_sig
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models_playbooks import PlaybookRunORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.db.repositories_personas import PersonaProfileRepository
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository
from agentdev.infrastructure.llm import LlamaServerClient, sanitize_for_cloud
from agentdev.infrastructure.skills import SkillLoader

from .context_packer import CrossProjectContextPacker
from .playbook_orchestration import run_free_chat_turns
from .playbook_report import export_playbook_report, safe_scenario_slug


def _finish_run_tx(
    session_factory: sessionmaker[Session],
    run_id: int,
    *,
    status: PlaybookRunStatus,
    stop_reason: PlaybookStopReason,
    rounds_completed: int,
    actual_cost: int,
    cloud_tokens_saved: int,
) -> PlaybookRunORM:
    def _finish() -> PlaybookRunORM:
        with session_factory() as session:
            row = PlaybookRepository(session).finish_run(
                run_id,
                status=status.value,
                stop_reason=stop_reason.value,
                rounds_completed=rounds_completed,
                actual_cost_micro_usd=actual_cost,
                cloud_tokens_saved=cloud_tokens_saved,
            )
            session.commit()
            assert row is not None
            return row

    return run_with_sqlite_retry(_finish)


class PlaybookRunner:
    """Runs bounded multi-role Playbook simulations with hard stop caps and JSONL telemetry."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        logs_dir: Path | None = None,
        global_skills_dir: Path | None = None,
        packer: CrossProjectContextPacker | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._logs_dir = logs_dir
        self._global_skills_dir = global_skills_dir
        self._packer = packer or CrossProjectContextPacker()

    def load_definition(self, path: Path) -> PlaybookDefinition:
        """Load and validate a playbook JSON file (`utf-8-sig` BOM safe)."""
        raw = load_json_utf8_sig(path)
        if not isinstance(raw, dict):
            raise ValueError("Playbook JSON root must be an object.")
        return validate_playbook_definition(raw)

    def _append_jsonl(self, run_id: int, event: dict[str, Any]) -> None:
        if self._logs_dir is None:
            return
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self._logs_dir / f"playbook-{run_id}.jsonl"
        with log_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")

    def _resolve_cast(self, cast: tuple[PlaybookCastMember, ...]) -> list[PlaybookCastMember]:
        assigned: set[str] = {m.cosmic_id for m in cast if m.cosmic_id}
        resolved: list[PlaybookCastMember] = []
        for member in cast:
            cid = member.cosmic_id or generate_cosmic_worker_id(
                member.role_id,
                existing_ids=assigned,
            )
            assigned.add(cid)
            resolved.append(
                PlaybookCastMember(
                    role_id=member.role_id,
                    council_seat=member.council_seat,
                    skill_refs=member.skill_refs,
                    persona_slug=member.persona_slug,
                    cosmic_id=cid,
                )
            )
        return resolved

    def _load_role(self, role_id: str) -> PersonaProfile:
        with self._session_factory() as session:
            persisted = PersonaProfileRepository(session).get_by_role_id(role_id)
        return persisted if persisted is not None else get_persona_preset(role_id)

    def run_playbook(
        self,
        definition: PlaybookDefinition,
        *,
        mode: PlaybookMode | None = None,
        llm_client: LlamaServerClient | None = None,
        cloud_sanitize: bool = False,
        llm_stack_label: str = "tier0-deterministic",
        apply_stage: bool = False,
        now_monotonic: Callable[[], float] = time.monotonic,
    ) -> PlaybookRunORM:
        """Execute a Playbook room simulation (defaults strictly to `--mode simulate`)."""
        effective_mode = mode or definition.default_mode
        cast = self._resolve_cast(definition.cast)
        start_mono = now_monotonic()
        max_wall_sec = float(definition.max_wall_minutes) * 60.0

        def _init() -> tuple[int, dict[str, tuple[int, str, int]]]:
            with self._session_factory() as session:
                p_repo = ProjectRepository(session)
                proj_refs: dict[str, tuple[int, str, int]] = {}
                for slug in definition.project_slugs:
                    proj = p_repo.get_by_slug(slug)
                    if proj is None:
                        raise ValueError(f"Unknown project slug '{slug}'.")
                    proj_refs[slug] = (proj.id, proj.local_path, int(proj.max_tier_allowed))
                row = PlaybookRepository(session).create_run(
                    name=definition.name,
                    mode=effective_mode.value,
                    definition_json=json.dumps(playbook_definition_to_dict(definition)),
                    llm_stack_label=llm_stack_label,
                )
                session.commit()
                return row.id, proj_refs

        run_id, proj_refs = run_with_sqlite_retry(_init)

        # Tier 0 context packs extracted outside any DB transaction.
        packs: dict[str, ProjectContextPack] = {}
        primary_root: Path | None = None
        project_max_tier = 3
        if proj_refs:
            first_slug, (_pid, first_path, first_tier) = next(iter(proj_refs.items()))
            primary_root = Path(first_path)
            project_max_tier = first_tier
            for slug, (_pid, path_str, _tier) in proj_refs.items():
                packs[slug] = self._packer.pack(Path(path_str), project_slug=slug)
        else:
            first_slug = "sandbox"

        loader = SkillLoader(global_skills_dir=self._global_skills_dir)
        captured_scenarios: list[CapturedScenario] = []
        actual_cost = 0
        cloud_tokens_saved = 0
        rounds_completed = 0
        final_status = PlaybookRunStatus.SUCCEEDED
        stop_reason = PlaybookStopReason.MAX_ROUNDS

        if definition.orchestration_mode == PlaybookOrchestrationMode.FREE_CHAT:
            st, sr, rc, ac, sv, sc = run_free_chat_turns(
                session_factory=self._session_factory, run_id=run_id, definition=definition,
                cast=cast, primary_root=primary_root, first_slug=first_slug,
                project_max_tier=project_max_tier, global_skills_dir=self._global_skills_dir,
                llm_client=llm_client, cloud_sanitize=cloud_sanitize, start_mono=start_mono,
                now_monotonic=now_monotonic, append_jsonl=self._append_jsonl,
            )
            if effective_mode == PlaybookMode.STAGE and st == PlaybookRunStatus.SUCCEEDED:
                if not apply_stage:
                    st, sr = PlaybookRunStatus.PAUSED_HITL, PlaybookStopReason.BLOCKED_HUMAN
                elif proj_refs:
                    self._stage_planned_goals(definition, proj_refs, sc)
            return _finish_run_tx(
                self._session_factory, run_id, status=st, stop_reason=sr,
                rounds_completed=rc, actual_cost=ac, cloud_tokens_saved=sv,
            )

        for round_no in range(1, definition.max_rounds + 1):
            if (now_monotonic() - start_mono) >= max_wall_sec:
                stop_reason = PlaybookStopReason.TIME_LIMIT
                break

            blocked_in_round = False
            cost_capped = False
            for turn_no, member in enumerate(cast, start=1):
                role = self._load_role(member.role_id)
                primary_skill_ref = member.skill_refs[0] if member.skill_refs else None
                skill = (
                    loader.resolve(primary_skill_ref, project_root=primary_root)
                    if primary_skill_ref
                    else None
                )
                with self._session_factory() as session:
                    avail_llms = LlmProfileCache.get_profiles(session)
                chain = resolve_effective_llm_chain(
                    project_max_tier,
                    role,
                    skill,
                    available_profiles=avail_llms,
                )
                llm_label = chain[0] if chain else "tier0-deterministic"
                position = "SUPPORT"
                summary = (
                    f"{role.role_id} ({member.cosmic_id}) reviewed '{definition.name}' "
                    f"for {first_slug} (round {round_no})."
                )
                tokens_in = 0
                cached_in = 0
                tokens_out = 0
                latency_ms = 0
                turn_cost = 0

                veto = evaluate_role_veto(
                    role.role_id,
                    role.veto_rules,
                    estimated_cost_micro_usd=actual_cost,
                    max_cost_micro_usd=definition.max_cost_micro_usd,
                    has_test_scenarios=(
                        bool(captured_scenarios)
                        or definition.goal_criterion != "require_qa_scenarios"
                    ),
                )
                if veto is not None:
                    position = "BLOCK"
                    summary = f"[{role.role_id} VETO] {veto}"
                elif llm_client is not None:
                    prompt = (
                        f"Playbook: {definition.name} | Round {round_no}\n"
                        f"Role: {role.role_id} ({member.cosmic_id}) | Seat: {member.council_seat}\n"
                        f"Skill: {skill.skill_id if skill else 'none'}\n"
                        f"Goal: {definition.goal_criterion}\n"
                    )
                    if cloud_sanitize:
                        san = sanitize_for_cloud(prompt)
                        if not san.allowed:
                            position = "BLOCK"
                            summary = f"Safety gate blocked turn: {san.rejection_reason}"
                        else:
                            prompt = san.sanitized_text
                    if position != "BLOCK":
                        res = llm_client.chat(
                            system_prompt="Provide a concise structured engineering assessment.",
                            user_prompt=prompt,
                            max_tokens=384,
                            temperature=0.2,
                        )
                        tokens_in = res.input_tokens
                        cached_in = res.cached_input_tokens
                        tokens_out = res.output_tokens
                        latency_ms = res.latency_ms
                        if not cloud_sanitize:
                            cloud_tokens_saved += tokens_in + tokens_out
                        if res.ok and res.text.strip():
                            summary = res.text.strip()[:500]
                else:
                    cloud_tokens_saved += 250

                actual_cost += turn_cost
                new_scenario: CapturedScenario | None = None
                if position != "BLOCK" and role.role_id in (
                    "product_manager",
                    "tester",
                    "qa",
                    "project_user_persona",
                ):
                    sc_key = f"r{round_no}_{role.short_prefix}_{turn_no}"
                    new_scenario = CapturedScenario(
                        scenario_id=sc_key,
                        title=f"[{role.role_id}] Verify {definition.name} ({first_slug})",
                        given_when_then=(
                            f"Given {first_slug} context, when {definition.name} executes "
                            f"round {round_no}, then {role.role_id} criteria hold."
                        ),
                        target_path=f"tests/scenarios/test_{safe_scenario_slug(sc_key)}.py",
                        priority=100 if role.role_id == "qa" else 200,
                        source_role=role.role_id,
                    )
                    captured_scenarios.append(new_scenario)

                def _persist_turn(
                    *,
                    _round: int = round_no,
                    _turn: int = turn_no,
                    _cid: str = str(member.cosmic_id),
                    _rid: str = role.role_id,
                    _sk: str | None = skill.skill_id if skill else primary_skill_ref,
                    _pos: str = position,
                    _sum: str = summary,
                    _llm: str = llm_label,
                    _tin: int = tokens_in,
                    _cin: int = cached_in,
                    _tout: int = tokens_out,
                    _lat: int = latency_ms,
                    _cost: int = turn_cost,
                    _sc: CapturedScenario | None = new_scenario,
                ) -> None:
                    with self._session_factory() as session:
                        pb_repo = PlaybookRepository(session)
                        pb_repo.add_event(
                            playbook_run_id=run_id, round_no=_round, turn_no=_turn,
                            cosmic_id=_cid, role_id=_rid, skill_id=_sk, position=_pos,
                            summary=_sum, llm_profile_id=_llm, input_tokens=_tin,
                            cached_input_tokens=_cin, output_tokens=_tout,
                            latency_ms=_lat, cost_micro_usd=_cost,
                        )
                        if _sc is not None:
                            pb_repo.add_scenario(
                                playbook_run_id=run_id, scenario_key=_sc.scenario_id,
                                title=_sc.title, given_when_then=_sc.given_when_then,
                                target_path=_sc.target_path, priority=_sc.priority,
                                source_role=_sc.source_role,
                            )
                        session.commit()

                run_with_sqlite_retry(_persist_turn)
                self._append_jsonl(
                    run_id,
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "run_id": run_id,
                        "round": round_no,
                        "turn": turn_no,
                        "cosmic_id": member.cosmic_id,
                        "role_id": role.role_id,
                        "skill_id": skill.skill_id if skill else primary_skill_ref,
                        "position": position,
                        "llm_profile_id": llm_label,
                        "cost_micro_usd": turn_cost,
                        "summary": summary,
                    },
                )
                if actual_cost > definition.max_cost_micro_usd:
                    cost_capped = True
                    break
                if position == "BLOCK":
                    blocked_in_round = True
                    break

            rounds_completed = round_no
            if cost_capped:
                final_status = PlaybookRunStatus.PAUSED_HITL
                stop_reason = PlaybookStopReason.COST_CAP
                break
            if blocked_in_round:
                final_status = PlaybookRunStatus.PAUSED_HITL
                stop_reason = PlaybookStopReason.BLOCKED_HUMAN
                break
            if (now_monotonic() - start_mono) >= max_wall_sec:
                stop_reason = PlaybookStopReason.TIME_LIMIT
                break
            if definition.goal_criterion in (
                "consensus_reached",
                "spec_approved_and_tests_passing",
                "all_scenarios_executed",
            ) and (captured_scenarios or definition.goal_criterion == "consensus_reached"):
                if effective_mode == PlaybookMode.STAGE and not apply_stage:
                    final_status = PlaybookRunStatus.PAUSED_HITL
                    stop_reason = PlaybookStopReason.BLOCKED_HUMAN
                else:
                    if effective_mode == PlaybookMode.STAGE and apply_stage and proj_refs:
                        self._stage_planned_goals(definition, proj_refs, captured_scenarios)
                    final_status = PlaybookRunStatus.SUCCEEDED
                    stop_reason = PlaybookStopReason.GOAL_MET
                break

        return _finish_run_tx(
            self._session_factory, run_id, status=final_status, stop_reason=stop_reason,
            rounds_completed=rounds_completed, actual_cost=actual_cost,
            cloud_tokens_saved=cloud_tokens_saved,
        )

    def _stage_planned_goals(
        self,
        definition: PlaybookDefinition,
        proj_refs: dict[str, tuple[int, str, int]],
        scenarios: list[CapturedScenario],
    ) -> None:
        with self._session_factory() as session:
            p_repo = ProjectRepository(session)
            g_repo = GoalRepository(session)
            t_repo = TaskRepository(session)
            for slug in proj_refs:
                proj = p_repo.get_by_slug(slug)
                if proj is None:
                    continue
                goal = g_repo.create(
                    project_id=proj.id,
                    title=f"[Playbook:{definition.name}] {len(scenarios)} scenario(s)"[:250],
                    goal_type="coverage-tests",
                    branch_group_slug="playbook",
                    base_branch=proj.default_branch,
                    push_and_pr=False,
                )
                t_repo.create(
                    goal_id=goal.id,
                    project_id=proj.id,
                    task_type="coverage-tests",
                    target_path=scenarios[0].target_path if scenarios else "tests/",
                    state=TaskState.PLANNED.value,
                    priority=100,
                )
                goal.status = TaskState.PLANNED.value
            session.commit()

    def export_report(
        self,
        run_id: int,
        *,
        export_scenarios_path: Path | None = None,
    ) -> str:
        """Render a Markdown report for `run_id` and optionally export captured scenarios."""
        return export_playbook_report(
            self._session_factory,
            run_id,
            export_scenarios_path=export_scenarios_path,
        )
