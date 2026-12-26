"""Optional Streamlit Control Plane (`agentdev ui`, requires `.[ui]` extra)."""

from __future__ import annotations

from dataclasses import asdict

from agentdev.application.control import ControlCommandService
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.ui.queries import (
    load_blocked_tasks,
    load_finops_summary,
    load_portfolio_snapshot,
    load_task_queue,
    load_workers,
)


def render_app() -> None:
    """Render the 4-tab Streamlit control plane backed exclusively by SQLite WAL."""
    import streamlit as st  # type: ignore[import-not-found]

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
            st.caption(f"DB: `{paths.db_path}`")
            for w in workers:
                health = "ONLINE" if w.llm_local_healthy else "OFFLINE"
                st.write(
                    f"**{w.worker_id}** · `{w.status}` · LLM: `{health}` (P={w.parallel_slots})"
                )

        tab_port, tab_queue, tab_finops, tab_hitl = st.tabs(
            ["Portfolio", "Live Queue & Subtasks", "FinOps & Tiers", "Review / HITL"]
        )

        with tab_port:
            if portfolio:
                st.dataframe([asdict(p) for p in portfolio], use_container_width=True)
            else:
                st.info("No projects registered yet. Run `agentdev project add ...`.")

        with tab_queue:
            if queue:
                st.dataframe([asdict(t) for t in queue], use_container_width=True)
            else:
                st.info("No tasks in queue.")

        with tab_finops:
            st.write(f"Total LLM calls: **{finops.total_calls}**")
            st.write(f"Secrets/PII redacted before cloud: **{finops.total_redactions}**")
            if finops.calls_by_tier:
                st.bar_chart({f"Tier {k}": v for k, v in sorted(finops.calls_by_tier.items())})
            else:
                st.info("No LLM calls recorded yet.")

        with tab_hitl:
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
