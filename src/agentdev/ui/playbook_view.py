"""Streamlit `Playbook Studio` tab with simulation launcher, scenarios, and A/B comparator."""

from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.control import ControlCommandService
from agentdev.application.playbooks import PlaybookRunner
from agentdev.domain.playbooks import (
    BUILTIN_SQUAD_PRESETS,
    PlaybookMode,
    PlaybookOrchestrationMode,
    get_playbook_preset,
    list_playbook_preset_names,
    playbook_definition_to_dict,
)
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.playbook_state import (
    compare_playbook_runs,
    load_playbook_events_page,
    load_playbook_runs_page,
    load_playbook_scenarios_page,
    materialize_playbook_as_planned_goal,
)
from agentdev.ui.queries import load_portfolio_snapshot
from agentdev.ui.tabs_ops import get_pagination_state, render_table_pagination


def render_playbook_studio_tab(
    st: Any,
    factory: sessionmaker[Session],
    logs_dir: Path,
    global_skills_dir: Path,
) -> None:
    """Render the `Playbook Studio` tab (placed outside `@st.fragment` auto-refresh)."""
    if fb := st.session_state.pop("playbook_studio_feedback", None):
        st.success(fb)

    st.caption(
        "Simulations default strictly to `simulate` mode (read-only in Git). "
        "Materializing captured scenarios into `PLANNED` goals requires explicit HITL approval."
    )

    with factory() as session:
        portfolio = load_portfolio_snapshot(session)
    proj_slugs = [p.slug for p in portfolio]

    with st.container(border=True):
        st.markdown("**Launch Autonomous Simulation (`mode=simulate`)**")
        l1, l2, l3 = st.columns([2, 2, 2])
        preset_name = l1.selectbox(
            "Playbook Preset",
            list(list_playbook_preset_names()),
            key="pb_studio_preset",
        )
        squad_opts = ["(preset default)", *BUILTIN_SQUAD_PRESETS.keys()]
        squad_choice = l2.selectbox("Squad Override", squad_opts, key="pb_studio_squad")
        sel_projects = l3.multiselect("Target Projects", proj_slugs, key="pb_studio_projects")

        b1, b2, b3, b4 = st.columns(4)
        max_wall = int(b1.number_input("Max Wall (min)", min_value=1, value=15, key="pb_wall"))
        max_rounds = int(b2.number_input("Max Rounds", min_value=1, value=3, key="pb_rounds"))
        max_cost_usd = float(
            b3.number_input("Max Cost (USD)", min_value=0.0, value=0.0, key="pb_cost")
        )
        stack_label = b4.text_input(
            "LLM Stack Label",
            value="tier0-deterministic",
            key="pb_stack_label",
        )
        o1, o2 = st.columns([2, 1])
        orch_mode = str(
            o1.selectbox(
                "Orchestration Mode",
                ["structured", "free_chat"],
                format_func=lambda v: (
                    "structured (deterministic turns)"
                    if v == "structured"
                    else "free_chat (Demo / AutoGen-style)"
                ),
                key="pb_orch_mode",
            )
        )
        max_turns = int(
            o2.number_input("Max Turns (free_chat)", min_value=2, value=10, key="pb_max_turns")
        )

        def _build_def() -> Any:
            defn = get_playbook_preset(preset_name, project_slugs=tuple(sel_projects))
            if squad_choice != "(preset default)":
                defn = replace(defn, cast=BUILTIN_SQUAD_PRESETS[squad_choice])
            cap_micro = max(0, int(round(max_cost_usd * 1_000_000)))
            return replace(
                defn,
                max_wall_minutes=max_wall,
                max_rounds=max_rounds,
                max_cost_micro_usd=cap_micro,
                default_mode=PlaybookMode.SIMULATE,
                orchestration_mode=PlaybookOrchestrationMode(orch_mode),
                max_turns=max_turns,
            )

        btn1, btn2 = st.columns(2)
        if btn1.button(
            "Run Quick Simulation (Tier 0 · simulate)",
            type="primary",
            disabled=button_disabled(st),
            use_container_width=True,
            key="pb_run_quick_btn",
        ):
            with ui_loading_guard(st, f"Running simulation '{preset_name}'..."):
                defn = _build_def()
                runner = PlaybookRunner(
                    factory,
                    logs_dir=logs_dir,
                    global_skills_dir=global_skills_dir,
                )
                run_obj = runner.run_playbook(
                    defn,
                    mode=PlaybookMode.SIMULATE,
                    llm_stack_label=stack_label.strip() or "tier0-deterministic",
                )
                st.session_state["playbook_studio_feedback"] = (
                    f"Run #{run_obj.id} (`{run_obj.name}`) completed -> "
                    f"status=`{run_obj.status}`, stop=`{run_obj.stop_reason}`."
                )
            st.rerun()

        if btn2.button(
            "Queue on Worker (IPC · simulate)",
            disabled=button_disabled(st),
            use_container_width=True,
            key="pb_queue_ipc_btn",
        ):
            with ui_loading_guard(st, f"Queueing '{preset_name}' on worker daemon..."):
                defn = _build_def()
                cmd_id = ControlCommandService(factory).enqueue(
                    "RUN_PLAYBOOK",
                    payload={
                        "definition": playbook_definition_to_dict(defn),
                        "mode": PlaybookMode.SIMULATE.value,
                        "orchestration_mode": orch_mode,
                        "max_turns": max_turns,
                        "llm_stack_label": stack_label.strip() or "tier0-deterministic",
                    },
                )
                st.session_state["playbook_studio_feedback"] = (
                    f"Queued `RUN_PLAYBOOK` IPC command #{cmd_id} (mode=simulate)."
                )
            st.rerun()

    r_page, r_size = get_pagination_state(st, key_prefix="pb_runs", default_page_size=15)
    with factory() as session:
        runs, runs_meta = load_playbook_runs_page(session, page=r_page, page_size=r_size)

    if not runs:
        st.info("No Playbook runs recorded yet. Launch a simulation above.")
        return

    st.markdown("**Playbook Runs**")
    st.dataframe([asdict(r) for r in runs], use_container_width=True, hide_index=True)
    render_table_pagination(st, key_prefix="pb_runs", meta=runs_meta, default_page_size=15)

    run_ids = [r.run_id for r in runs]
    run_labels = {r.run_id: f"#{r.run_id} {r.name} ({r.llm_stack_label})" for r in runs}
    sel_run_id = int(
        st.selectbox(
            "Inspect Run",
            options=run_ids,
            format_func=lambda rid: run_labels.get(int(rid), str(rid)),
            key="pb_inspect_run_id",
        )
    )

    e_page, e_size = get_pagination_state(st, key_prefix="pb_events", default_page_size=25)
    s_page, s_size = get_pagination_state(st, key_prefix="pb_scenarios", default_page_size=25)
    with factory() as session:
        events, ev_meta = load_playbook_events_page(
            session, sel_run_id, page=e_page, page_size=e_size
        )
        scenarios, sc_meta = load_playbook_scenarios_page(
            session, sel_run_id, page=s_page, page_size=s_size
        )

    st.markdown("**Turn Events & Telemetry**")
    if events:
        with st.expander("Live Dialogue Feed (Chat Bubbles)", expanded=True):
            for ev in events[:12]:
                with st.container(border=True):
                    st.markdown(
                        f"**`{ev.cosmic_id}`** ({ev.role_id}) · `{ev.position}` · "
                        f"T{ev.turn_no}"
                    )
                    st.caption(ev.summary)
        st.dataframe([asdict(e) for e in events], use_container_width=True, hide_index=True)
        render_table_pagination(st, key_prefix="pb_events", meta=ev_meta, default_page_size=25)
    else:
        st.caption("No events recorded for this run.")

    st.markdown("**Captured Test Scenarios & HITL Materialization**")
    if scenarios:
        st.dataframe([asdict(s) for s in scenarios], use_container_width=True, hide_index=True)
        render_table_pagination(st, key_prefix="pb_scenarios", meta=sc_meta, default_page_size=25)
    else:
        st.caption("No test scenarios captured for this run.")

    m1, m2 = st.columns([2.5, 1.5])
    mat_proj = m1.selectbox(
        "Target Project for PLANNED Goal",
        proj_slugs or ["(none)"],
        key="pb_mat_project",
    )
    if m2.button(
        "Materialize as PLANNED Goal",
        disabled=button_disabled(st, not proj_slugs),
        use_container_width=True,
        key="pb_materialize_btn",
    ):
        with ui_loading_guard(st, f"Materializing run #{sel_run_id} as PLANNED goal..."):

            def _mat() -> int:
                with factory() as session:
                    gid = materialize_playbook_as_planned_goal(session, sel_run_id, mat_proj)
                    session.commit()
                    return gid

            goal_id = run_with_sqlite_retry(_mat)
            st.session_state["playbook_studio_feedback"] = (
                f"Materialized run #{sel_run_id} as `PLANNED` Goal #{goal_id} in `{mat_proj}`."
            )
        st.rerun()

    if len(run_ids) >= 2:
        with st.container(border=True):
            st.markdown("**A/B Model-Stack Benchmark Comparator (Exact `micro_usd`)**")
            c_a, c_b = st.columns(2)
            run_a = int(
                c_a.selectbox(
                    "Run A (Baseline)",
                    options=run_ids,
                    index=1,
                    format_func=lambda rid: run_labels.get(int(rid), str(rid)),
                    key="pb_ab_run_a",
                )
            )
            run_b = int(
                c_b.selectbox(
                    "Run B (Candidate)",
                    options=run_ids,
                    index=0,
                    format_func=lambda rid: run_labels.get(int(rid), str(rid)),
                    key="pb_ab_run_b",
                )
            )
            with factory() as session:
                cmp = compare_playbook_runs(session, run_a, run_b)
            mc = st.columns(4)
            mc[0].metric(
                "Cost (micro_usd)",
                f"{cmp.cost_b_micro_usd:,}",
                delta=f"{cmp.cost_delta_micro_usd:+,}",
            )
            mc[1].metric(
                "Cloud Tokens Saved",
                f"{cmp.tokens_saved_b:,}",
                delta=f"{cmp.tokens_saved_delta:+,}",
            )
            mc[2].metric(
                "Scenarios Captured",
                str(cmp.scenarios_b),
                delta=f"{cmp.scenarios_b - cmp.scenarios_a:+d}",
            )
            mc[3].metric(
                "Rounds",
                str(cmp.rounds_b),
                delta=f"{cmp.rounds_b - cmp.rounds_a:+d}",
            )
            st.caption(cmp.summary)
