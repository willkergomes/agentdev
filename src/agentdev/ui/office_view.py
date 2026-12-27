"""Pluggable Streamlit UI page registry and 2D Virtual Office view."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.flows import FlowRunner
from agentdev.ui.council_view import render_graph_and_council_page
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.office_3d import render_virtual_office_3d_page
from agentdev.ui.office_state import (
    build_office_snapshot,
    render_office_svg,
    wrap_office_svg_html,
)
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

    view_dim = str(
        st.radio(
            "Office Dimension",
            ["2D (SVG)", "3D (Demo)"],
            horizontal=True,
            label_visibility="collapsed",
            key="office_dimension_toggle",
        )
    )
    if view_dim == "3D (Demo)":
        render_virtual_office_3d_page(st, factory, logs_dir)
        return

    f_page, f_size = get_pagination_state(st, key_prefix="office_flows", default_page_size=10)
    with factory() as session:
        snapshot = build_office_snapshot(session)
        flow_runs, flow_meta = load_flow_runs_page(session, page=f_page, page_size=f_size)

    mode = str(st.session_state.get("office_view_mode", "normal"))
    if mode not in ("normal", "fullscreen", "minimized"):
        mode = "normal"

    t_left, t_mid, t_right = st.columns([3.5, 0.85, 0.85])
    if mode == "normal":
        t_left.caption(
            "Live spatial view of registered projects, active workers, "
            "Persona Council debates, and declarative flows."
        )
        if t_mid.button(
            "⛶ Fullscreen",
            key="office_btn_fs",
            use_container_width=True,
            disabled=button_disabled(st),
        ):
            st.session_state["office_view_mode"] = "fullscreen"
            st.rerun()
        if t_right.button(
            "— Minimize",
            key="office_btn_min",
            use_container_width=True,
            disabled=button_disabled(st),
        ):
            st.session_state["office_view_mode"] = "minimized"
            st.rerun()
        svg = render_office_svg(snapshot)
        components.html(wrap_office_svg_html(svg), height=560, scrolling=False)
    elif mode == "fullscreen":
        t_left.caption("Fullscreen focus mode — click Exit or use ⛶ inside the floorplan.")
        if t_mid.button(
            "↙ Exit",
            key="office_btn_norm",
            use_container_width=True,
            disabled=button_disabled(st),
        ):
            st.session_state["office_view_mode"] = "normal"
            st.rerun()
        if t_right.button(
            "— Minimize",
            key="office_btn_min_fs",
            use_container_width=True,
            disabled=button_disabled(st),
        ):
            st.session_state["office_view_mode"] = "minimized"
            st.rerun()
        svg = render_office_svg(snapshot)
        components.html(wrap_office_svg_html(svg), height=800, scrolling=False)
        return
    else:
        with st.container(border=True):
            m1, m2, m3 = st.columns([3.5, 0.9, 0.85])
            m1.markdown(
                f"**Virtual Office (2D) minimized** · `{len(snapshot.stations)}` projects · "
                f"`{snapshot.blocked_total}` HITL blocked · updated `{snapshot.updated_at_label}`"
            )
            if m2.button(
                "＋ Expand",
                key="office_btn_exp",
                use_container_width=True,
                disabled=button_disabled(st),
            ):
                st.session_state["office_view_mode"] = "normal"
                st.rerun()
            if m3.button(
                "⛶ Fullscreen",
                key="office_btn_fs_min",
                use_container_width=True,
                disabled=button_disabled(st),
            ):
                st.session_state["office_view_mode"] = "fullscreen"
                st.rerun()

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
                if st.button(
                    "Resume Selected Flow",
                    type="primary",
                    key="office_resume_flow_btn",
                    disabled=button_disabled(st),
                ):
                    with ui_loading_guard(st, f"Resuming declarative flow #{sel_id}..."):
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
            name="Virtual Office 3D (Demo)",
            render=render_virtual_office_3d_page,
            auto_refresh=False,
        ),
        UIPluginPage(
            name="Graph & Council",
            render=render_graph_and_council_page,
            auto_refresh=False,
        ),
    )
