"""Optional 5-tab Streamlit Control Plane (`agentdev ui`, requires `.[ui]` extra)."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from agentdev.application.control import ControlCommandService
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.toolchains import detect_project_venv_python
from agentdev.ui.queries import (
    load_blocked_tasks,
    load_finops_summary,
    load_portfolio_snapshot,
    load_task_queue,
    load_workers,
)
from agentdev.ui.tabs_ops import render_logs_and_diffs_tab, render_planner_tab


def render_app() -> None:
    """Render the 5-tab Streamlit control plane backed exclusively by SQLite WAL."""
    import streamlit as st

    st.set_page_config(page_title="agentdev Control Plane", layout="wide")
    st.title("agentdev Control Plane")

    paths = resolve_agentdev_home()
    if not paths.db_path.is_file():
        st.warning(f"Database not initialized at `{paths.db_path}`. Run `agentdev init` first.")
        return

    engine = init_database(paths.db_path)
    factory = create_session_factory(engine)
    commands = ControlCommandService(factory)

    try:
        with factory() as session:
            workers = load_workers(session)
            portfolio = load_portfolio_snapshot(session)
            finops = load_finops_summary(session)
            queue = load_task_queue(session)
            blocked = load_blocked_tasks(session)

        cols = st.columns(4)
        cols[0].metric("Cloud Tokens Saved", f"{finops.cloud_tokens_saved:,}")
        cols[1].metric("Actual Spend", f"${finops.actual_cost_micro_usd / 1_000_000:.4f}")
        cols[2].metric(
            "Frontier Avoided",
            f"${finops.baseline_cloud_cost_micro_usd / 1_000_000:.4f}",
        )
        cols[3].metric("Blocked (HITL)", len(blocked))

        with st.sidebar:
            st.subheader("Worker Controls")
            if st.button("Pause All Workers"):
                commands.enqueue("PAUSE")
                st.success("Queued PAUSE command.")
            if st.button("Resume All Workers"):
                commands.enqueue("RESUME")
                st.success("Queued RESUME command.")
            new_p = st.number_input("Parallel slots", min_value=1, max_value=8, value=1)
            new_cd = st.number_input("Cooldown (s)", min_value=0, max_value=600, value=20)
            if st.button("Apply Worker Config"):
                commands.enqueue(
                    "UPDATE_CONFIG",
                    payload={"parallel_slots": int(new_p), "cooldown_seconds": int(new_cd)},
                )
                st.success("Queued UPDATE_CONFIG command.")
            st.caption(f"DB: `{paths.db_path}`")
            for w in workers:
                health = "ONLINE" if w.llm_local_healthy else "OFFLINE"
                st.write(
                    f"**{w.worker_id}** · `{w.status}` · LLM: `{health}` (P={w.parallel_slots})"
                )

        tab_port, tab_plan, tab_queue, tab_logs, tab_finops = st.tabs(
            [
                "Portfolio & Controls",
                "Queue Builder & AI Planner",
                "Live Queue & Subtasks",
                "Live Logs & Diff Inspector",
                "FinOps & HITL",
            ]
        )

        with tab_port:
            if portfolio:
                st.dataframe([asdict(p) for p in portfolio], use_container_width=True)
            else:
                st.info("No projects registered yet.")
            with st.form("register_project_form"):
                st.caption("Register New Repository")
                slug = st.text_input("Slug")
                local_path = st.text_input("Local path")
                lang = st.selectbox("Prompt language", ["en", "pt-br", "es"])
                max_tier = st.selectbox("Max tier", [0, 1, 2, 3], index=1)
                if st.form_submit_button("Register Project") and slug and local_path:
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

        with tab_plan:
            render_planner_tab(st, factory, portfolio)

        with tab_queue:
            if queue:
                st.dataframe([asdict(t) for t in queue], use_container_width=True)
                cancel_id = st.number_input("Goal ID to cancel", min_value=1, step=1, value=1)
                if st.button("Cancel Goal"):
                    commands.enqueue("CANCEL_GOAL", payload={"goal_id": int(cancel_id)})
                    st.warning(f"Queued CANCEL_GOAL for #{int(cancel_id)}.")
            else:
                st.info("No tasks in queue.")

        with tab_logs:
            render_logs_and_diffs_tab(st, factory, paths.logs_dir)

        with tab_finops:
            st.write(f"Total LLM calls: **{finops.total_calls}**")
            st.write(f"Secrets/PII redacted before cloud: **{finops.total_redactions}**")
            if finops.calls_by_tier:
                st.bar_chart({f"Tier {k}": v for k, v in sorted(finops.calls_by_tier.items())})
            st.divider()
            st.subheader("Human-in-the-Loop Approvals")
            if not blocked:
                st.success("No tasks awaiting human approval.")
            for item in blocked:
                label = f"Task #{item.task_id} — {item.project_slug} ({item.target_path})"
                with st.expander(label):
                    st.write(f"Reason: {item.blocked_reason or 'Unknown'}")
                    c1, c2 = st.columns(2)
                    if c1.button("Approve Next Tier", key=f"approve-{item.task_id}"):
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
    finally:
        engine.dispose()


if __name__ == "__main__":
    render_app()
