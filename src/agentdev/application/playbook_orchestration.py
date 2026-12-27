"""Dynamic AutoGen-style `free_chat` orchestration engine for Playbook live demos."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.personas import (
    PersonaProfile,
    get_persona_preset,
    resolve_effective_llm_chain,
)
from agentdev.domain.playbooks import (
    CapturedScenario,
    PlaybookCastMember,
    PlaybookDefinition,
    PlaybookRunStatus,
    PlaybookStopReason,
    detect_free_chat_convergence,
    evaluate_role_veto,
    select_next_free_chat_speaker,
)
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.db.repositories_personas import PersonaProfileRepository
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository
from agentdev.infrastructure.llm import LlamaServerClient, sanitize_for_cloud
from agentdev.infrastructure.skills import SkillLoader


def _slugify(text: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in text.lower())
    return cleaned.strip("_")[:48] or "scenario"


def _pick_mention(cast: Sequence[PlaybookCastMember], current_role: str) -> str:
    for member in cast:
        if member.role_id != current_role:
            return f"@{member.role_id}"
    return f"@{current_role}"


def build_demo_free_chat_line(
    *,
    role_id: str,
    cosmic_id: str,
    target_slug: str,
    playbook_name: str,
    cast: Sequence[PlaybookCastMember],
    turn_no: int,
    max_turns: int,
    all_spoken: bool,
    scenarios_count: int,
) -> tuple[str, str]:
    """Build lively, realistic Tier 0 demo dialogue chaining personas via `@mentions`."""
    other_roles = [m.role_id for m in cast if m.role_id != role_id]

    def _mention_or(preferred: str) -> str:
        return f"@{preferred}" if preferred in other_roles else _pick_mention(cast, role_id)

    if all_spoken and scenarios_count > 0 and turn_no >= max(len(cast) + 1, 3):
        return (
            "SUPPORT",
            f"All perspectives aligned for {target_slug} ({scenarios_count} scenario(s) captured "
            f"in '{playbook_name}'). [CONSENSUS]",
        )
    if turn_no == max_turns:
        return (
            "SUPPORT",
            f"Wrapping up demo discussion for '{playbook_name}' on {target_slug}. [DONE]",
        )

    templates: dict[str, tuple[str, str]] = {
        "product_manager": (
            "PROPOSE",
            f"Let's kick off '{playbook_name}' for {target_slug} focusing on high-value user "
            f"flows and clear acceptance criteria. {_mention_or('architect')} can we keep the "
            f"contract minimal?",
        ),
        "architect": (
            "SUPPORT",
            f"Agreed! Checking Clean Architecture boundaries and <=450 line cap on {target_slug}. "
            f"Pure domain first, thin adapter around it. {_mention_or('developer')} how clean "
            f"is the edit scope?",
        ),
        "developer": (
            "SUPPORT",
            f"Scope looks super small inside an isolated git worktree — zero risk to main! "
            f"Docstrings stay on local llama-server. {_mention_or('qa')} what edge-case scenarios "
            f"should we lock down?",
        ),
        "qa": (
            "CONCERN",
            f"I want explicit negative-path test scenarios and zero warnings from ruff/mypy "
            f"before sign-off on {target_slug}. {_mention_or('cfo')} are we within our "
            f"micro_usd budget cap?",
        ),
        "tester": (
            "SUPPORT",
            f"Drafting isolated pytest edge-case scenarios for {target_slug} so we can prove "
            f"behavior deterministically. {_mention_or('qa')} ready to inspect.",
        ),
        "cfo": (
            "SUPPORT",
            f"FinOps audit green! Running mostly Tier 0/1 keeps spend at 0 micro_usd with maximum "
            f"cloud tokens saved. {_mention_or('product_manager')} ready to converge?",
        ),
        "ceo": (
            "SUPPORT",
            f"Strong ROI and crisp risk containment on '{playbook_name}'. "
            f"{_mention_or('cto')} confirm cross-repo alignment.",
        ),
        "cto": (
            "SUPPORT",
            f"Contracts stay additive and backward-compatible across linked repos. "
            f"{_mention_or('architect')} verify spec traceability.",
        ),
        "pmo": (
            "SUPPORT",
            f"Dependencies mapped and synced for {target_slug}. "
            f"{_mention_or('doc_specialist')} please queue local doc hygiene.",
        ),
        "doc_specialist": (
            "SUPPORT",
            f"Docstrings and repo context digest fit 100% on local llama-server (0 cloud tokens). "
            f"{_mention_or('tester')} passing to verification.",
        ),
        "project_user_persona": (
            "CONCERN",
            f"From an end-user standpoint on {target_slug}, I need clear feedback and safe "
            f"rollback if something fails. {_mention_or('qa')} please capture that scenario!",
        ),
    }
    return templates.get(
        role_id,
        (
            "SUPPORT",
            f"{cosmic_id} reviewed '{playbook_name}' for {target_slug} (turn {turn_no}). "
            f"{_pick_mention(cast, role_id)} your thoughts?",
        ),
    )


def run_free_chat_turns(
    *,
    session_factory: sessionmaker[Session],
    run_id: int,
    definition: PlaybookDefinition,
    cast: Sequence[PlaybookCastMember],
    primary_root: Path | None,
    first_slug: str,
    project_max_tier: int,
    global_skills_dir: Path | None,
    llm_client: LlamaServerClient | None,
    cloud_sanitize: bool,
    start_mono: float,
    now_monotonic: Callable[[], float],
    append_jsonl: Callable[[int, dict[str, Any]], None],
) -> tuple[PlaybookRunStatus, PlaybookStopReason, int, int, int, list[CapturedScenario]]:
    """Run dynamic AutoGen-style `free_chat` turns bounded by time, turns, cost, and vetoes."""
    loader = SkillLoader(global_skills_dir=global_skills_dir)
    max_wall_sec = float(definition.max_wall_minutes) * 60.0
    turn_counts: dict[str, int] = {}
    captured_scenarios: list[CapturedScenario] = []
    actual_cost = 0
    cloud_tokens_saved = 0
    last_speaker_role: str | None = None
    last_summary = ""
    turns_completed = 0
    final_status = PlaybookRunStatus.SUCCEEDED
    stop_reason = PlaybookStopReason.MAX_ROUNDS

    for turn_no in range(1, definition.max_turns + 1):
        if (now_monotonic() - start_mono) >= max_wall_sec:
            stop_reason = PlaybookStopReason.TIME_LIMIT
            break

        member = select_next_free_chat_speaker(
            cast,
            last_speaker_role=last_speaker_role,
            last_summary=last_summary,
            turn_counts=turn_counts,
        )
        with session_factory() as session:
            persisted = PersonaProfileRepository(session).get_by_role_id(member.role_id)
            avail_llms = LlmProfileCache.get_profiles(session)
        role: PersonaProfile = persisted if persisted is not None else get_persona_preset(
            member.role_id
        )
        skill_ref = member.skill_refs[0] if member.skill_refs else None
        skill = (
            loader.resolve(skill_ref, project_root=primary_root) if skill_ref else None
        )
        chain = resolve_effective_llm_chain(
            project_max_tier, role, skill, available_profiles=avail_llms
        )
        llm_label = chain[0] if chain else "tier0-deterministic"

        tokens_in = cached_in = tokens_out = latency_ms = turn_cost = 0
        all_spoken = all(
            turn_counts.get(m.role_id, 0) > 0 for m in cast if m.role_id != role.role_id
        )

        veto = evaluate_role_veto(
            role.role_id,
            role.veto_rules,
            estimated_cost_micro_usd=actual_cost,
            max_cost_micro_usd=definition.max_cost_micro_usd,
            has_test_scenarios=(
                bool(captured_scenarios) or definition.goal_criterion != "require_qa_scenarios"
            ),
        )
        if veto is not None:
            position, summary = "BLOCK", f"[{role.role_id} VETO] {veto}"
        elif llm_client is not None:
            prompt = (
                f"Free-chat demo turn {turn_no}/{definition.max_turns} for '{definition.name}'\n"
                f"Role: {role.role_id} ({member.cosmic_id})\n"
                f"Last message: {last_summary or '(opening)'}\n"
                "Reply concisely, @mention one peer role, or end with [CONSENSUS]."
            )
            if cloud_sanitize:
                san = sanitize_for_cloud(prompt)
                if not san.allowed:
                    position, summary = "BLOCK", f"Safety gate blocked turn: {san.rejection_reason}"
                else:
                    prompt = san.sanitized_text
                    position = "SUPPORT"
                    summary = ""
            else:
                position, summary = "SUPPORT", ""
            if position != "BLOCK":
                res = llm_client.chat(
                    system_prompt="You are participating in a lively concise engineering debate.",
                    user_prompt=prompt,
                    max_tokens=256,
                    temperature=0.4,
                )
                tokens_in, cached_in = res.input_tokens, res.cached_input_tokens
                tokens_out, latency_ms = res.output_tokens, res.latency_ms
                if not cloud_sanitize:
                    cloud_tokens_saved += tokens_in + tokens_out
                summary = (
                    res.text.strip()[:500]
                    if (res.ok and res.text.strip())
                    else build_demo_free_chat_line(
                        role_id=role.role_id,
                        cosmic_id=str(member.cosmic_id),
                        target_slug=first_slug,
                        playbook_name=definition.name,
                        cast=cast,
                        turn_no=turn_no,
                        max_turns=definition.max_turns,
                        all_spoken=all_spoken,
                        scenarios_count=len(captured_scenarios),
                    )[1]
                )
        else:
            position, summary = build_demo_free_chat_line(
                role_id=role.role_id,
                cosmic_id=str(member.cosmic_id),
                target_slug=first_slug,
                playbook_name=definition.name,
                cast=cast,
                turn_no=turn_no,
                max_turns=definition.max_turns,
                all_spoken=all_spoken,
                scenarios_count=len(captured_scenarios),
            )
            cloud_tokens_saved += 220

        actual_cost += turn_cost
        turn_counts[role.role_id] = turn_counts.get(role.role_id, 0) + 1
        last_speaker_role = role.role_id
        last_summary = summary
        turns_completed = turn_no

        new_sc: CapturedScenario | None = None
        if position != "BLOCK" and role.role_id in (
            "product_manager", "tester", "qa", "project_user_persona"
        ):
            sc_key = f"fc_t{turn_no}_{role.short_prefix}"
            new_sc = CapturedScenario(
                scenario_id=sc_key,
                title=f"[{role.role_id}] Free-chat scenario for {first_slug}",
                given_when_then=(
                    f"Given {first_slug} during '{definition.name}', when turn {turn_no} runs, "
                    f"then {role.role_id} checks pass."
                ),
                target_path=f"tests/scenarios/test_{_slugify(sc_key)}.py",
                priority=100 if role.role_id == "qa" else 200,
                source_role=role.role_id,
            )
            captured_scenarios.append(new_sc)

        def _persist(
            *,
            _t: int = turn_no,
            _cid: str = str(member.cosmic_id),
            _rid: str = role.role_id,
            _sk: str | None = skill.skill_id if skill else skill_ref,
            _pos: str = position,
            _sum: str = summary,
            _llm: str = llm_label,
            _tin: int = tokens_in,
            _cin: int = cached_in,
            _tout: int = tokens_out,
            _lat: int = latency_ms,
            _cost: int = turn_cost,
            _sc: CapturedScenario | None = new_sc,
        ) -> None:
            with session_factory() as session:
                pb_repo = PlaybookRepository(session)
                pb_repo.add_event(
                    playbook_run_id=run_id,
                    round_no=1,
                    turn_no=_t,
                    cosmic_id=_cid,
                    role_id=_rid,
                    skill_id=_sk,
                    position=_pos,
                    summary=_sum,
                    llm_profile_id=_llm,
                    input_tokens=_tin,
                    cached_input_tokens=_cin,
                    output_tokens=_tout,
                    latency_ms=_lat,
                    cost_micro_usd=_cost,
                )
                if _sc is not None:
                    pb_repo.add_scenario(
                        playbook_run_id=run_id,
                        scenario_key=_sc.scenario_id,
                        title=_sc.title,
                        given_when_then=_sc.given_when_then,
                        target_path=_sc.target_path,
                        priority=_sc.priority,
                        source_role=_sc.source_role,
                    )
                session.commit()

        run_with_sqlite_retry(_persist)
        append_jsonl(
            run_id,
            {
                "ts": datetime.now(UTC).isoformat(),
                "run_id": run_id,
                "orchestration": "free_chat",
                "turn": turn_no,
                "cosmic_id": member.cosmic_id,
                "role_id": role.role_id,
                "position": position,
                "llm_profile_id": llm_label,
                "cost_micro_usd": turn_cost,
                "summary": summary,
            },
        )
        if actual_cost > definition.max_cost_micro_usd:
            return (
                PlaybookRunStatus.PAUSED_HITL,
                PlaybookStopReason.COST_CAP,
                turns_completed,
                actual_cost,
                cloud_tokens_saved,
                captured_scenarios,
            )
        if position == "BLOCK":
            return (
                PlaybookRunStatus.PAUSED_HITL,
                PlaybookStopReason.BLOCKED_HUMAN,
                turns_completed,
                actual_cost,
                cloud_tokens_saved,
                captured_scenarios,
            )
        if detect_free_chat_convergence(summary):
            return (
                PlaybookRunStatus.SUCCEEDED,
                PlaybookStopReason.GOAL_MET,
                turns_completed,
                actual_cost,
                cloud_tokens_saved,
                captured_scenarios,
            )

    return (
        final_status,
        stop_reason,
        turns_completed,
        actual_cost,
        cloud_tokens_saved,
        captured_scenarios,
    )
