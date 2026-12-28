"""Streamlit Control Plane (`agentdev ui`, requires `.[ui]` extra) — 4-workspace IA."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.control import (
    ControlCommandService,
    cancel_goal_now,
    resume_goal_now,
)
from agentdev.application.deferred_scheduler import wake_goal_now
from agentdev.application.worker_recovery import unlock_worker
from agentdev.domain.models import TaskState
from agentdev.infrastructure.config import load_dotenv_if_present, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.ui.council_view import render_graph_and_council_page
from agentdev.ui.loading import (
    button_disabled,
    render_busy_banner_if_active,
    ui_loading_guard,
)
from agentdev.ui.office_3d import render_virtual_office_3d_page
from agentdev.ui.office_view import get_builtin_ui_plugins, render_virtual_office_page
from agentdev.ui.queries import (
    load_blocked_tasks,
    load_blocked_tasks_page,
    load_finops_summary,
    load_portfolio_snapshot,
    load_task_queue_page,
    load_workers,
)
from agentdev.ui.refresh import (
    DEFAULT_REFRESH_SECONDS,
    compute_run_every,
    resolve_default_refresh_seconds,
    select_interval_options,
)
from agentdev.ui.tabs_llm import render_llm_profiles_tab
from agentdev.ui.tabs_ops import (
    get_pagination_state,
    render_deliveries_tab,
    render_logs_and_diffs_tab,
    render_planner_tab,
    render_table_pagination,
)
from agentdev.ui.tabs_personas import render_personas_tab
from agentdev.ui.tabs_projects import render_projects_tab
from agentdev.ui.tabs_workers import render_workers_manager_tab
from agentdev.ui.telemetry import load_sidebar_llm_telemetry

WORKSPACES = ("Office", "Work", "Deliberate", "Ops & Settings")
_BUILTIN_REPLACED = frozenset(
    {"Virtual Office (2D)", "Virtual Office 3D (Demo)", "Graph & Council"}
)


_SESSION_FACTORY_CACHE: dict[str, sessionmaker[Session]] = {}


def _cached_session_factory(st: Any, db_path_str: str) -> sessionmaker[Session]:
    del st
    factory = _SESSION_FACTORY_CACHE.get(db_path_str)
    if factory is None:
        engine = init_database(Path(db_path_str))
        factory = create_session_factory(engine)
        _SESSION_FACTORY_CACHE[db_path_str] = factory
    return factory


def _run_fragment(st: Any, run_every: int | None, fn: Any) -> None:
    st.fragment(run_every=run_every)(fn)()


def _render_kpis(st: Any, factory: sessionmaker[Session]) -> None:
    with factory() as session:
        finops = load_finops_summary(session)
        blocked_count = len(load_blocked_tasks(session))
    cols = st.columns(4)
    cols[0].metric("Cloud Tokens Saved", f"{finops.cloud_tokens_saved:,}")
    cols[1].metric("Actual Spend", f"${finops.actual_cost_micro_usd / 1_000_000:.4f}")
    cols[2].metric(
        "Frontier Avoided",
        f"${finops.baseline_cloud_cost_micro_usd / 1_000_000:.4f}",
    )
    cols[3].metric("Blocked (HITL)", blocked_count)
    st.caption(f"Last updated: {datetime.now().strftime('%H:%M:%S')}")


def _render_llm_telemetry(st: Any, factory: sessionmaker[Session]) -> None:
    with factory() as session:
        tel = load_sidebar_llm_telemetry(session)
    state = "ONLINE" if tel.online else "OFFLINE"
    tps_val = tel.live_tps if tel.live_tps is not None else tel.avg_tps_db
    tps_str = f"{tps_val:.1f} tk/s" if tps_val is not None else "n/a"
    with st.container(border=True):
        st.markdown(f"**Local LLM / GPU** · `{state}`")
        st.caption(
            f"Model: `{tel.model}` · n_ctx: `{tel.n_ctx}`  \n"
            f"Slots: `{tel.busy_slots}/{tel.total_slots}` · Speed: `{tps_str}`  \n"
            f"KV cache: `{tel.live_kv_cache_tokens:,}` live · "
            f"`{tel.total_cached_tokens_db:,}` total hits  \n"
            f"Runtime: {tel.runtime_state} · Preset: {tel.hw_preset_id} · "
            f"VRAM: {tel.vram_used_mb}/{tel.vram_budget_mb} MB · "
            f"Swaps avoided: {tel.swaps_avoided}"
        )


def _render_workers_status(st: Any, factory: sessionmaker[Session], logs_dir: Path) -> None:
    with factory() as session:
        workers = load_workers(session)
    if not workers:
        st.caption("No workers registered yet.")
        return
    for w in workers:
        health = "ONLINE" if w.llm_local_healthy else "OFFLINE"
        hb_str = w.last_heartbeat_at.strftime("%H:%M:%S")
        pid_badge = (
            "REMOTE" if w.pid_alive is None else ("ALIVE" if w.pid_alive else "DEAD PID")
        )
        stale_badge = " · **STALE?**" if w.is_stale else ""
        role_badge = f" · role `{w.role_id}`" if w.role_id else ""
        with st.container(border=True):
            st.markdown(
                f"**{w.worker_id}**  \n`{w.status}` · `{pid_badge}` · LLM `{health}` "
                f"· P={w.parallel_slots}{role_badge} · hb `{hb_str}`{stale_badge}"
            )
            if w.active_task_summary:
                st.caption(f"↳ Running: {w.active_task_summary}")
            with st.expander("Manage / Unlock"):
                action_label = st.radio(
                    "Stuck task action",
                    ["Re-queue task (READY)", "Skip task (FAILED)"],
                    key=f"unlock_action_{w.worker_id}",
                )
                action: Literal["requeue", "fail"] = (
                    "fail" if action_label.startswith("Skip") else "requeue"
                )
                if st.button(
                    "Unlock Worker State", key=f"unlock_{w.worker_id}", disabled=button_disabled(st)
                ):
                    with ui_loading_guard(st, f"Unlocking worker '{w.worker_id}'..."):
                        res = unlock_worker(
                            factory, w.worker_id, task_action=action,
                            force_kill=False, logs_dir=logs_dir,
                        )
                    st.success(res.note)
                    st.rerun()
                if w.pid_alive is True:
                    st.warning(f"PID {w.pid} is still running locally.")
                    confirm = st.checkbox(
                        "Confirm force kill PID", key=f"confirm_kill_{w.worker_id}"
                    )
                    if st.button(
                        "Force Kill PID & Unlock",
                        disabled=button_disabled(st, not confirm),
                        key=f"kill_{w.worker_id}",
                    ):
                        with ui_loading_guard(st, f"Force killing PID {w.pid} & unlocking..."):
                            res = unlock_worker(
                                factory, w.worker_id, task_action=action,
                                force_kill=True, logs_dir=logs_dir,
                            )
                        st.success(res.note)
                        st.rerun()


def _render_queue_live(
    st: Any, factory: sessionmaker[Session], *, project_slug: str | None, state: str | None
) -> None:
    page, page_size = get_pagination_state(st, key_prefix="queue_list", default_page_size=25)
    with factory() as session:
        queue, meta = load_task_queue_page(
            session, page=page, page_size=page_size, project_slug=project_slug, state=state
        )
    if queue:
        st.dataframe([asdict(t) for t in queue], width="stretch", hide_index=True)
        render_table_pagination(st, key_prefix="queue_list", meta=meta, default_page_size=25)
    else:
        st.info("No tasks match the current filter.")


def _render_finops_and_hitl_live(
    st: Any,
    factory: sessionmaker[Session],
    commands: ControlCommandService,
) -> None:
    page, page_size = get_pagination_state(st, key_prefix="hitl_list", default_page_size=10)
    with factory() as session:
        finops = load_finops_summary(session)
        blocked, meta = load_blocked_tasks_page(session, page=page, page_size=page_size)
    m1, m2 = st.columns(2)
    m1.metric("Total LLM Calls", finops.total_calls)
    m2.metric("Secrets / PII Redacted Before Cloud", finops.total_redactions)
    if finops.calls_by_tier:
        st.bar_chart({f"Tier {k}": v for k, v in sorted(finops.calls_by_tier.items())})
    st.divider()
    st.subheader("Human-in-the-Loop Approvals")
    if not blocked:
        st.success("All clear — no tasks awaiting human approval.")
    for item in blocked:
        label = f"Task #{item.task_id} — {item.project_slug} ({item.target_path})"
        with st.expander(label):
            st.write(f"Reason: {item.blocked_reason or 'Unknown'}")
            c1, c2 = st.columns(2)
            if c1.button(
                "Approve Next Tier",
                type="primary",
                key=f"approve-{item.task_id}",
                disabled=button_disabled(st),
            ):
                with ui_loading_guard(st, f"Approving tier escalation for task #{item.task_id}..."):
                    commands.enqueue(
                        "APPROVE_TIER_ESCALATION",
                        payload={
                            "task_id": item.task_id,
                            "target_tier": min(3, item.current_tier + 1),
                        },
                    )
                st.success("Queued escalation approval.")
            if c2.button(
                "Retry Same Tier",
                key=f"retry-{item.task_id}",
                disabled=button_disabled(st),
            ):
                with ui_loading_guard(st, f"Queueing retry for task #{item.task_id}..."):
                    commands.enqueue("RETRY_TASK", payload={"task_id": item.task_id})
                st.success("Queued retry.")
    render_table_pagination(st, key_prefix="hitl_list", meta=meta, default_page_size=10)


def render_app() -> None:
    """Render the 4-workspace Streamlit Control Plane with active-page auto-refresh."""
    load_dotenv_if_present()
    import streamlit as st

    st.set_page_config(page_title="agentdev Control Plane", layout="wide")
    render_busy_banner_if_active(st)
    st.title("agentdev Control Plane")

    paths = resolve_agentdev_home()
    if not paths.db_path.is_file():
        st.warning(f"Database not initialized at `{paths.db_path}`. Run `agentdev init` first.")
        return

    factory = _cached_session_factory(st, str(paths.db_path))
    commands = ControlCommandService(factory)

    default_sec = resolve_default_refresh_seconds()
    interval_options = select_interval_options(default_sec)
    default_idx = (
        interval_options.index(default_sec)
        if default_sec in interval_options
        else interval_options.index(DEFAULT_REFRESH_SECONDS)
    )

    with st.sidebar:
        with st.container(border=True):
            st.markdown("**Live Auto-Refresh**")
            auto_enabled = st.toggle(
                "Auto-refresh active view",
                value=default_sec > 0,
                key="ui_auto_refresh_enabled",
            )
            interval_sec = st.selectbox(
                "Interval (s)",
                options=interval_options,
                index=default_idx,
                disabled=not auto_enabled,
                key="ui_auto_refresh_interval",
            )
            if st.button(
                "Refresh Now",
                width="stretch",
                disabled=button_disabled(st),
            ):
                with ui_loading_guard(st, "Refreshing control plane..."):
                    st.rerun()
        run_every = compute_run_every(bool(auto_enabled), int(interval_sec))

        st.markdown("**Worker Controls**")
        wc1, wc2 = st.columns(2)
        if wc1.button("Pause All", width="stretch", disabled=button_disabled(st)):
            with ui_loading_guard(st, "Queueing PAUSE command..."):
                commands.enqueue("PAUSE")
            st.success("Queued PAUSE.")
        if wc2.button("Resume All", width="stretch", disabled=button_disabled(st)):
            with ui_loading_guard(st, "Queueing RESUME command..."):
                commands.enqueue("RESUME")
            st.success("Queued RESUME.")
        with st.expander("Worker Settings"):
            new_p = st.number_input("Parallel slots", min_value=1, max_value=8, value=1)
            new_cd = st.number_input("Cooldown (s)", min_value=0, max_value=600, value=20)
            if st.button(
                "Apply Config",
                type="primary",
                width="stretch",
                disabled=button_disabled(st),
            ):
                with ui_loading_guard(st, "Applying worker configuration..."):
                    commands.enqueue(
                        "UPDATE_CONFIG",
                        payload={"parallel_slots": int(new_p), "cooldown_seconds": int(new_cd)},
                    )
                st.success("Queued UPDATE_CONFIG.")

        st.divider()
        _run_fragment(st, run_every, lambda: _render_llm_telemetry(st, factory))
        st.markdown("**Workers**")
        _run_fragment(st, run_every, lambda: _render_workers_status(st, factory, paths.logs_dir))
        st.caption(f"DB: `{paths.db_path}`")

    _run_fragment(st, run_every, lambda: _render_kpis(st, factory))

    extra_plugins = {
        p.name: p for p in get_builtin_ui_plugins() if p.name not in _BUILTIN_REPLACED
    }
    nav_pages = (*WORKSPACES, *extra_plugins.keys())
    active_page = st.radio(
        "Workspace",
        nav_pages,
        horizontal=True,
        label_visibility="collapsed",
        key="ui_active_page",
    )

    if active_page == "Office":
        office_mode = st.radio(
            "Office View", ["2D (SVG)", "3D (Demo)"], horizontal=True, key="ui_office_view_mode"
        )
        if office_mode == "2D (SVG)":
            _run_fragment(
                st, run_every, lambda: render_virtual_office_page(st, factory, paths.logs_dir)
            )
        else:
            render_virtual_office_3d_page(st, factory, paths.logs_dir)

    elif active_page == "Work":
        tab_q, tab_plan, tab_p, tab_pr = st.tabs(
            ["Live Queue & Subtasks", "Plan & Queue", "Registered Projects", "Deliveries & PRs"]
        )
        with tab_q:
            with factory() as session:
                slug_opts = ["All", *(p.slug for p in load_portfolio_snapshot(session))]
            state_opts = ["All", *(s.value for s in TaskState)]
            c_proj, c_state = st.columns(2)
            sel_proj = c_proj.selectbox("Filter Project", slug_opts, key="queue_filter_project")
            sel_state = c_state.selectbox("Filter State", state_opts, key="queue_filter_state")
            _run_fragment(
                st,
                run_every,
                lambda: _render_queue_live(
                    st,
                    factory,
                    project_slug=None if sel_proj == "All" else sel_proj,
                    state=None if sel_state == "All" else sel_state,
                ),
            )
            with st.expander("Cancel / Resume a Goal"):
                cancel_id = st.number_input("Goal ID", min_value=1, step=1, value=1)
                c_can, c_res, c_wake = st.columns(3)
                if c_can.button("Cancel Goal", disabled=button_disabled(st)):
                    with ui_loading_guard(st, f"Cancelling goal #{int(cancel_id)}..."):
                        ok, detail = cancel_goal_now(
                            factory, int(cancel_id), runtime_root=paths.home_dir / "runtime"
                        )
                    if ok:
                        st.warning(detail)
                        st.rerun()
                    st.error(detail)
                if c_res.button("Resume Failed Goal", disabled=button_disabled(st)):
                    with ui_loading_guard(st, f"Resuming goal #{int(cancel_id)}..."):
                        ok, detail, _ = resume_goal_now(factory, int(cancel_id))
                    if ok:
                        st.success(detail)
                        st.rerun()
                    st.error(detail)
                if c_wake.button("Wake Deferred Goal", disabled=button_disabled(st)):
                    with ui_loading_guard(st, f"Waking deferred goal #{int(cancel_id)}..."):
                        ok, detail, _ = wake_goal_now(factory, int(cancel_id))
                    if ok:
                        st.success(detail)
                        st.rerun()
                    st.error(detail)
        with tab_plan:
            with factory() as session:
                portfolio = load_portfolio_snapshot(session)
            render_planner_tab(st, factory, portfolio)
        with tab_p:
            render_projects_tab(st, factory, run_every, _run_fragment)
        with tab_pr:
            render_deliveries_tab(st, factory, paths.worktrees_dir, paths.logs_dir)

    elif active_page == "Deliberate":
        render_graph_and_council_page(st, factory, paths.logs_dir)

    elif active_page == "Ops & Settings":
        tab_workers, tab_logs, tab_finops, tab_llm, tab_team = st.tabs(
            [
                "Workers",
                "Logs & Diffs",
                "FinOps & HITL",
                "LLM Tiers & Hardware",
                "Personas & Skills",
            ]
        )
        with tab_workers:
            render_workers_manager_tab(st, factory, paths.home_dir, paths.logs_dir)
        with tab_logs:
            _run_fragment(
                st, run_every, lambda: render_logs_and_diffs_tab(st, factory, paths.logs_dir)
            )
        with tab_finops:
            _run_fragment(
                st, run_every, lambda: _render_finops_and_hitl_live(st, factory, commands)
            )
        with tab_llm:
            render_llm_profiles_tab(st, factory)
        with tab_team:
            render_personas_tab(st, factory, paths.home_dir / "skills")

    elif active_page in extra_plugins:
        plugin = extra_plugins[active_page]
        if plugin.auto_refresh:
            _run_fragment(st, run_every, lambda p=plugin: p.render(st, factory, paths.logs_dir))
        else:
            plugin.render(st, factory, paths.logs_dir)


if __name__ == "__main__":
    render_app()
