"""Streamlit Control Plane (`agentdev ui`, requires `.[ui]` extra) — 5-workspace IA."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.control import ControlCommandService
from agentdev.application.delivery import DeliveryLifecycleService
from agentdev.application.worker_recovery import unlock_worker
from agentdev.domain.models import TaskState
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.toolchains import detect_project_venv_python
from agentdev.ui.council_view import render_graph_and_council_page
from agentdev.ui.graph_state import load_deliveries_page
from agentdev.ui.office_view import get_builtin_ui_plugins, render_virtual_office_page
from agentdev.ui.pagination import paginate_sequence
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
from agentdev.ui.tabs_ops import (
    get_pagination_state,
    render_logs_and_diffs_tab,
    render_planner_tab,
    render_table_pagination,
)

WORKSPACES = (
    "Overview & Office",
    "Projects & Queue",
    "Plan & Build",
    "Logs & FinOps",
    "Ecosystem (Graph, Council & Flows)",
)
_BUILTIN_REPLACED = frozenset({"Virtual Office (2D)", "Graph & Council"})


def _cached_session_factory(st: Any, db_path_str: str) -> sessionmaker[Session]:
    def _build(path_key: str) -> sessionmaker[Session]:
        engine = init_database(Path(path_key))
        return create_session_factory(engine)

    cached_build = st.cache_resource(show_spinner=False)(_build)
    factory: sessionmaker[Session] = cached_build(db_path_str)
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
        with st.container(border=True):
            st.markdown(
                f"**{w.worker_id}**  \n`{w.status}` · `{pid_badge}` · LLM `{health}` "
                f"· P={w.parallel_slots} · hb `{hb_str}`{stale_badge}"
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
                if st.button("Unlock Worker State", key=f"unlock_{w.worker_id}"):
                    res = unlock_worker(
                        factory,
                        w.worker_id,
                        task_action=action,
                        force_kill=False,
                        logs_dir=logs_dir,
                    )
                    st.success(res.note)
                    st.rerun()
                if w.pid_alive is True:
                    st.warning(f"PID {w.pid} is still running locally.")
                    confirm = st.checkbox(
                        "Confirm force kill PID",
                        key=f"confirm_kill_{w.worker_id}",
                    )
                    if st.button(
                        "Force Kill PID & Unlock",
                        disabled=not confirm,
                        key=f"kill_{w.worker_id}",
                    ):
                        res = unlock_worker(
                            factory,
                            w.worker_id,
                            task_action=action,
                            force_kill=True,
                            logs_dir=logs_dir,
                        )
                        st.success(res.note)
                        st.rerun()


def _render_portfolio_live(st: Any, factory: sessionmaker[Session]) -> None:
    page, page_size = get_pagination_state(st, key_prefix="portfolio_list", default_page_size=25)
    with factory() as session:
        portfolio = load_portfolio_snapshot(session)
    if portfolio:
        page_rows, meta = paginate_sequence(portfolio, page=page, page_size=page_size)
        st.dataframe([asdict(p) for p in page_rows], use_container_width=True, hide_index=True)
        render_table_pagination(st, key_prefix="portfolio_list", meta=meta, default_page_size=25)
    else:
        st.info("No projects registered yet.")


def _render_queue_live(
    st: Any,
    factory: sessionmaker[Session],
    *,
    project_slug: str | None,
    state: str | None,
) -> None:
    page, page_size = get_pagination_state(st, key_prefix="queue_list", default_page_size=25)
    with factory() as session:
        queue, meta = load_task_queue_page(
            session,
            page=page,
            page_size=page_size,
            project_slug=project_slug,
            state=state,
        )
    if queue:
        st.dataframe([asdict(t) for t in queue], use_container_width=True, hide_index=True)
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
            if c1.button("Approve Next Tier", type="primary", key=f"approve-{item.task_id}"):
                commands.enqueue(
                    "APPROVE_TIER_ESCALATION",
                    payload={
                        "task_id": item.task_id,
                        "target_tier": min(3, item.current_tier + 1),
                    },
                )
                st.success("Queued escalation approval.")
            if c2.button("Retry Same Tier", key=f"retry-{item.task_id}"):
                commands.enqueue("RETRY_TASK", payload={"task_id": item.task_id})
                st.success("Queued retry.")
    render_table_pagination(st, key_prefix="hitl_list", meta=meta, default_page_size=10)


def render_app() -> None:
    """Render the 5-workspace Streamlit Control Plane with active-page auto-refresh."""
    import streamlit as st

    st.set_page_config(page_title="agentdev Control Plane", layout="wide")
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
            if st.button("Refresh Now", use_container_width=True):
                st.rerun()
        run_every = compute_run_every(bool(auto_enabled), int(interval_sec))

        st.markdown("**Worker Controls**")
        wc1, wc2 = st.columns(2)
        if wc1.button("Pause All", use_container_width=True):
            commands.enqueue("PAUSE")
            st.success("Queued PAUSE.")
        if wc2.button("Resume All", use_container_width=True):
            commands.enqueue("RESUME")
            st.success("Queued RESUME.")
        with st.expander("Worker Settings"):
            new_p = st.number_input("Parallel slots", min_value=1, max_value=8, value=1)
            new_cd = st.number_input("Cooldown (s)", min_value=0, max_value=600, value=20)
            if st.button("Apply Config", type="primary", use_container_width=True):
                commands.enqueue(
                    "UPDATE_CONFIG",
                    payload={"parallel_slots": int(new_p), "cooldown_seconds": int(new_cd)},
                )
                st.success("Queued UPDATE_CONFIG.")

        st.divider()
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

    if active_page == "Overview & Office":
        _run_fragment(
            st,
            run_every,
            lambda: render_virtual_office_page(st, factory, paths.logs_dir),
        )

    elif active_page == "Projects & Queue":
        tab_q, tab_p, tab_pr = st.tabs(
            ["Live Queue & Subtasks", "Registered Projects", "Deliveries & PRs"]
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
            with st.expander("Cancel a Goal"):
                cancel_id = st.number_input("Goal ID to cancel", min_value=1, step=1, value=1)
                if st.button("Cancel Goal"):
                    commands.enqueue("CANCEL_GOAL", payload={"goal_id": int(cancel_id)})
                    st.warning(f"Queued CANCEL_GOAL for #{int(cancel_id)}.")
        with tab_p:
            _run_fragment(st, run_every, lambda: _render_portfolio_live(st, factory))
            with st.expander("Register New Repository"), st.form("register_project_form"):
                slug = st.text_input("Slug")
                local_path = st.text_input("Local path")
                lang = st.selectbox("Prompt language", ["en", "pt-br", "es"])
                max_tier = st.selectbox("Max tier", [0, 1, 2, 3], index=1)
                if (
                    st.form_submit_button("Register Project", type="primary")
                    and slug
                    and local_path
                ):
                    repo = Path(local_path).expanduser().resolve()
                    if repo.is_dir():
                        with factory() as session:
                            ProjectRepository(session).add(
                                slug=slug,
                                name=slug,
                                local_path=str(repo),
                                venv_python_path=detect_project_venv_python(repo),
                                prompt_language=lang,
                                max_tier_allowed=int(max_tier),
                            )
                            session.commit()
                        st.success(f"Registered `{slug}`.")
                    else:
                        st.error(f"Directory not found: {repo}")
        with tab_pr:
            d_page, d_size = get_pagination_state(
                st, key_prefix="deliveries_list", default_page_size=20
            )
            with factory() as session:
                del_rows, del_meta = load_deliveries_page(session, page=d_page, page_size=d_size)
            if del_rows:
                st.dataframe(
                    [asdict(r) for r in del_rows], use_container_width=True, hide_index=True
                )
                render_table_pagination(
                    st, key_prefix="deliveries_list", meta=del_meta, default_page_size=20
                )
            else:
                st.info("No git deliveries recorded yet.")
            pr_svc = DeliveryLifecycleService(
                factory, worktrees_root=paths.worktrees_dir, logs_dir=paths.logs_dir
            )
            fb = st.session_state.get("pr_last_feedback")
            if fb:
                st.info(fb)
            if st.button(
                "Reconcile Open PRs & Cleanup",
                type="primary",
                help="Checks PR_OPEN rows on GitHub (gh/PAT); cleans merged/closed worktrees.",
                key="pr_reconcile_btn",
            ):
                with st.spinner("Checking open PRs on GitHub and cleaning merged/closed..."):
                    res_list = pr_svc.reconcile_open_prs(auto_cleanup=True)
                msg = (
                    "No PR_OPEN deliveries to reconcile."
                    if not res_list
                    else " | ".join(
                        f"#{r.delivery_id}: {r.status} ({r.detail})" for r in res_list
                    )
                )
                st.session_state["pr_last_feedback"] = msg
                st.rerun()
            pc1, pc2, pc3 = st.columns([1, 1.2, 1.2])
            sel_del_id = int(
                pc1.number_input("Delivery ID", min_value=1, step=1, value=1, key="pr_del_id")
            )
            if pc2.button("Push & Open PR", help="Push branch & open Draft PR.", key="pr_push_btn"):
                with st.spinner(f"Pushing delivery #{sel_del_id} and opening Draft PR..."):
                    r_push = pr_svc.push_and_open_pr(sel_del_id)
                st.session_state["pr_last_feedback"] = (
                    f"#{r_push.delivery_id}: {r_push.status} — {r_push.detail}"
                )
                st.rerun()
            if pc3.button(
                "Clean Worktree & Branch",
                help="Remove worktree & delete local agentdev/* branch.",
                key="pr_clean_btn",
            ):
                with st.spinner(f"Cleaning delivery #{sel_del_id}..."):
                    r_cln = pr_svc.cleanup_delivery(sel_del_id)
                st.session_state["pr_last_feedback"] = (
                    f"#{r_cln.delivery_id}: {r_cln.status} — {r_cln.detail}"
                )
                st.rerun()

    elif active_page == "Plan & Build":
        with factory() as session:
            portfolio = load_portfolio_snapshot(session)
        render_planner_tab(st, factory, portfolio)

    elif active_page == "Logs & FinOps":
        tab_logs, tab_finops = st.tabs(["Live Logs & Diffs", "FinOps & HITL Approvals"])
        with tab_logs:
            _run_fragment(
                st,
                run_every,
                lambda: render_logs_and_diffs_tab(st, factory, paths.logs_dir),
            )
        with tab_finops:
            _run_fragment(
                st,
                run_every,
                lambda: _render_finops_and_hitl_live(st, factory, commands),
            )

    elif active_page == "Ecosystem (Graph, Council & Flows)":
        render_graph_and_council_page(st, factory, paths.logs_dir)

    elif active_page in extra_plugins:
        plugin = extra_plugins[active_page]
        if plugin.auto_refresh:
            _run_fragment(st, run_every, lambda p=plugin: p.render(st, factory, paths.logs_dir))
        else:
            plugin.render(st, factory, paths.logs_dir)


if __name__ == "__main__":
    render_app()
