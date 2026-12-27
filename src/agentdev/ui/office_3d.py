"""Hybrid Three.js WebGL + Offline 3D Canvas Virtual Office (`Virtual Office 3D (Demo)`)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.playbooks import PlaybookRunner
from agentdev.domain.playbooks import (
    PlaybookMode,
    PlaybookOrchestrationMode,
    get_playbook_preset,
)
from agentdev.infrastructure.db.models_council import CouncilMessageORM, CouncilSessionORM
from agentdev.infrastructure.db.models_playbooks import PlaybookEventORM, PlaybookRunORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.office_state import build_office_snapshot
from agentdev.ui.playbook_state import resolve_cosmic_badge
from agentdev.ui.queries import load_finops_summary

_ASSET_PATH = Path(__file__).resolve().parent / "assets" / "office_3d.html"


def build_office_3d_payload(session: Session) -> dict[str, Any]:
    """Build a JSON-serializable 3D studio scene payload from live SQLite WAL state."""
    snapshot = build_office_snapshot(session)
    finops = load_finops_summary(session)

    playbook_meta: dict[str, Any] = {}
    turns: list[dict[str, Any]] = []

    latest_pb = session.scalar(select(PlaybookRunORM).order_by(PlaybookRunORM.id.desc()).limit(1))
    if latest_pb is not None:
        try:
            defn = json.loads(latest_pb.definition_json or "{}")
            orch_mode = str(defn.get("orchestration_mode") or "structured")
        except (ValueError, TypeError):
            orch_mode = "structured"
        playbook_meta = {
            "run_id": latest_pb.id,
            "name": latest_pb.name,
            "mode": latest_pb.mode,
            "status": latest_pb.status,
            "stop_reason": latest_pb.stop_reason or "",
            "orchestration_mode": orch_mode,
        }
        ev_rows = list(
            session.scalars(
                select(PlaybookEventORM)
                .where(PlaybookEventORM.playbook_run_id == latest_pb.id)
                .order_by(PlaybookEventORM.round_no.asc(), PlaybookEventORM.turn_no.asc())
                .limit(40)
            ).all()
        )
        for ev in ev_rows:
            badge, scale, color = resolve_cosmic_badge(ev.role_id)
            turns.append(
                {
                    "round_no": ev.round_no,
                    "turn_no": ev.turn_no,
                    "cosmic_id": ev.cosmic_id,
                    "role_id": ev.role_id,
                    "role_badge": badge,
                    "cosmic_scale": scale,
                    "color": color,
                    "position": ev.position,
                    "summary": ev.summary,
                }
            )
    else:
        latest_c = session.scalar(
            select(CouncilSessionORM).order_by(CouncilSessionORM.id.desc()).limit(1)
        )
        if latest_c is not None:
            playbook_meta = {
                "name": latest_c.topic,
                "mode": "council",
                "status": latest_c.status,
                "stop_reason": latest_c.status,
                "orchestration_mode": "structured",
            }
            msgs = list(
                session.scalars(
                    select(CouncilMessageORM)
                    .where(CouncilMessageORM.session_id == latest_c.id)
                    .order_by(CouncilMessageORM.turn_no.asc())
                    .limit(16)
                ).all()
            )
            for m in msgs:
                turns.append(
                    {
                        "round_no": 1,
                        "turn_no": m.turn_no,
                        "cosmic_id": f"{m.persona_role.lower()}-{m.speaker_project_id}",
                        "role_id": m.persona_role.lower(),
                        "role_badge": m.persona_role[:4],
                        "cosmic_scale": "star" if m.persona_role == "MAINTAINER" else "planet",
                        "color": "#38bdf8",
                        "position": m.position,
                        "summary": m.summary,
                    }
                )

    stations = [
        {
            "slug": st.slug,
            "label": st.label,
            "active_tasks": st.active_tasks,
            "blocked_tasks": st.blocked_tasks,
            "status": st.status,
            "purpose": st.purpose,
            "tech_stack": st.tech_stack,
        }
        for st in snapshot.stations
    ]
    workers = [
        {
            "agent_id": av.agent_id,
            "label": av.label,
            "role": av.role,
            "role_badge": av.role_badge,
            "cosmic_scale": av.cosmic_scale or "moon",
            "zone": av.zone,
            "target_slug": av.target_slug,
            "speech_bubble": av.speech_bubble,
            "mood": av.mood,
        }
        for av in snapshot.avatars
        if av.zone != "MEETING"
    ]
    return {
        "updated_at": snapshot.updated_at_label,
        "stations": stations,
        "workers": workers,
        "turns": turns,
        "playbook": playbook_meta,
        "kpis": {
            "cloud_tokens_saved": int(finops.cloud_tokens_saved),
            "actual_cost_micro_usd": int(finops.actual_cost_micro_usd),
            "baseline_cloud_cost_micro_usd": int(finops.baseline_cloud_cost_micro_usd),
            "blocked_total": int(snapshot.blocked_total),
        },
    }


def render_office_3d_html(payload: Mapping[str, Any]) -> str:
    """Inject escaped JSON payload into the packaged hybrid 3D studio HTML asset."""
    template = _ASSET_PATH.read_text(encoding="utf-8")
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("__SCENE_DATA_JSON__", safe_json)


def render_virtual_office_3d_page(
    st: Any,
    factory: sessionmaker[Session],
    logs_dir: Path,
) -> None:
    """Render the interactive game-grade `Virtual Office 3D (Demo)` stage inside Streamlit."""
    import streamlit.components.v1 as components

    if fb := st.session_state.pop("office3d_feedback", None):
        st.success(fb)

    c1, c2, c3, c4 = st.columns([2.8, 1.8, 1.1, 1.2])
    c1.caption(
        "Hybrid 3D Orbital Studio (Three.js WebGL + automatic 100% offline 3D Canvas fallback). "
        "Drag to orbit, scroll to zoom, press Play on the Stage Replay Bar."
    )
    if c2.button(
        "Run Live Free-Chat Demo",
        type="primary",
        use_container_width=True,
        key="o3d_run_demo_btn",
        disabled=button_disabled(st),
    ):
        with ui_loading_guard(st, "Launching AutoGen-style free_chat demo..."):
            with factory() as session:
                projs = ProjectRepository(session).list_all()
                slugs = tuple(p.slug for p in projs[:2])
            preset = get_playbook_preset("feature-kickoff", project_slugs=slugs)
            from dataclasses import replace

            demo_def = replace(
                preset,
                orchestration_mode=PlaybookOrchestrationMode.FREE_CHAT,
                max_turns=8,
                default_mode=PlaybookMode.SIMULATE,
            )
            run_obj = PlaybookRunner(
                factory,
                logs_dir=logs_dir,
                global_skills_dir=logs_dir.parent / "skills",
            ).run_playbook(demo_def, mode=PlaybookMode.SIMULATE, llm_stack_label="demo-free-chat")
            st.session_state["office3d_feedback"] = (
                f"Live Free-Chat Demo Run #{run_obj.id} ready on stage (`{run_obj.stop_reason}`)."
            )
        st.rerun()

    if c3.button(
        "Sync Live State",
        use_container_width=True,
        key="o3d_sync_btn",
        disabled=button_disabled(st),
    ):
        with ui_loading_guard(st, "Syncing 3D studio state..."):
            st.rerun()

    stage_size = str(
        c4.selectbox(
            "Stage height",
            ["Standard (680px)", "Tall Stage (860px)"],
            key="o3d_height_mode",
            label_visibility="collapsed",
        )
    )
    height = 860 if stage_size.startswith("Tall") else 680

    with factory() as session:
        payload = build_office_3d_payload(session)
    components.html(render_office_3d_html(payload), height=height, scrolling=False)
