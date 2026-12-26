"""Pluggable Streamlit UI page registry and 2D Virtual Office view."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.flows import FlowRunner
from agentdev.ui.council_view import render_graph_and_council_page
from agentdev.ui.office_state import build_office_snapshot, render_office_svg
from agentdev.ui.queries import load_flow_runs_page
from agentdev.ui.tabs_ops import get_pagination_state, render_table_pagination


@dataclass(frozen=True)
class UIPluginPage:
    """Declarative pluggable page registered into `agentdev ui` navigation."""

    name: str
    render: Callable[[Any, sessionmaker[Session], Path], None]
    auto_refresh: bool = True


def render_virtual_office_page(
    st: Any,
    factory: sessionmaker[Session],
    logs_dir: Path,
) -> None:
    """Render the live SVG 2D Virtual Office plus recent council cards and flow runs."""
    import streamlit.components.v1 as components

    st.caption(
        "Live spatial view of registered projects, active workers, "
        "Persona Council debates, and declarative flows."
    )

    f_page, f_size = get_pagination_state(st, key_prefix="office_flows", default_page_size=10)
    with factory() as session:
        snapshot = build_office_snapshot(session)
        flow_runs, flow_meta = load_flow_runs_page(session, page=f_page, page_size=f_size)

    svg = render_office_svg(snapshot)
    components.html(svg, height=610, scrolling=False)

    c1, c2 = st.columns([1.15, 1])
    with c1:
        st.subheader("Latest Council Speech Log")
        if snapshot.recent_messages:
            for msg in snapshot.recent_messages:
                with st.container(border=True):
                    if ": " in msg:
                        header, body = msg.split(": ", 1)
                        st.markdown(f"**{header}**")
                        st.caption(body)
                    else:
                        st.write(msg)
        else:
            st.info("No Persona Council sessions recorded yet.")
    with c2:
        st.subheader("Recent Declarative Flow Runs")
        if flow_runs:
            rows = [
                asdict(
                    _FlowSummary(
                        id=r.id,
                        name=r.name,
                        status=r.status,
                        step_index=r.current_step_index,
                    )
                )
                for r in flow_runs
            ]
            st.dataframe(rows, use_container_width=True, hide_index=True)
            render_table_pagination(
                st, key_prefix="office_flows", meta=flow_meta, default_page_size=10
            )
            paused = [r for r in flow_runs if r.status == "PAUSED_HITL"]
            if paused:
                sel_id = int(
                    st.selectbox(
                        "Resume PAUSED_HITL Flow",
                        options=[r.id for r in paused],
                        key="office_resume_flow_id",
                    )
                )
                if st.button("Resume Selected Flow", type="primary", key="office_resume_flow_btn"):
                    resumed = FlowRunner(factory, logs_dir=logs_dir).resume_flow(sel_id)
                    st.success(f"Flow #{resumed.id} resumed -> status `{resumed.status}`.")
                    st.rerun()
        else:
            st.info("No declarative flow runs recorded yet.")


@dataclass(frozen=True)
class _FlowSummary:
    id: int
    name: str
    status: str
    step_index: int


def get_builtin_ui_plugins() -> tuple[UIPluginPage, ...]:
    """Return built-in pluggable UI pages mounted into `agentdev ui`."""
    return (
        UIPluginPage(
            name="Virtual Office (2D)",
            render=render_virtual_office_page,
            auto_refresh=True,
        ),
        UIPluginPage(
            name="Graph & Council",
            render=render_graph_and_council_page,
            auto_refresh=False,
        ),
    )
