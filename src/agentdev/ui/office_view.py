"""Pluggable Streamlit UI page registry and 2D Virtual Office view."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.ui.office_state import build_office_snapshot, render_office_svg
from agentdev.ui.queries import load_flow_runs_page
from agentdev.ui.tabs_ops import render_page_caption, render_pagination_controls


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
    """Render the live SVG 2D Virtual Office plus recent council and flow summaries."""
    _ = logs_dir
    import streamlit.components.v1 as components

    f_page, f_size = render_pagination_controls(
        st, key_prefix="office_flows", default_page_size=10
    )
    with factory() as session:
        snapshot = build_office_snapshot(session)
        flow_runs, flow_meta = load_flow_runs_page(session, page=f_page, page_size=f_size)

    svg = render_office_svg(snapshot)
    components.html(svg, height=560, scrolling=False)

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Latest Council Speech Log")
        if snapshot.recent_messages:
            for msg in snapshot.recent_messages:
                st.write(f"- {msg}")
        else:
            st.info("No Persona Council sessions recorded yet.")
    with c2:
        st.subheader("Recent Declarative Flow Runs")
        render_page_caption(st, flow_meta)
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
            st.dataframe(rows, use_container_width=True)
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
    )
