"""Extracted Streamlit tab for Registered Projects, profiling, and repository onboarding."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.project_profiler import ProjectProfilerService
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import detect_project_venv_python
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.pagination import paginate_sequence
from agentdev.ui.queries import load_portfolio_snapshot
from agentdev.ui.tabs_ops import get_pagination_state, render_table_pagination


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


def render_projects_tab(
    st: Any,
    factory: sessionmaker[Session],
    run_every: int | None,
    run_fragment_fn: Callable[[Any, int | None, Callable[[], None]], None],
) -> None:
    """Render portfolio table, Re-profile actions, and Register New Repository form."""
    run_fragment_fn(st, run_every, lambda: _render_portfolio_live(st, factory))
    if prof_fb := st.session_state.pop("profile_last_feedback", None):
        st.success(prof_fb)

    with factory() as session:
        prof_slugs = [p.slug for p in load_portfolio_snapshot(session)]

    pc1, pc2, pc3, pc4 = st.columns([2, 1.5, 1.5, 1.5])
    sel_prof = pc1.selectbox(
        "Project to re-profile",
        prof_slugs or ["(none)"],
        key="profile_sel_slug",
        label_visibility="collapsed",
    )
    prof_llm = pc2.checkbox("Enrich with LLM", value=False, key="profile_use_llm")
    if pc3.button(
        "Re-profile Selected",
        disabled=button_disabled(st, not prof_slugs),
        use_container_width=True,
    ):
        with ui_loading_guard(st, f"Profiling '{sel_prof}' & detecting links..."):
            llm_c = LlamaServerClient() if prof_llm else None
            with factory() as session:
                proj_obj = ProjectRepository(session).get_by_slug(sel_prof)
                if proj_obj is not None:
                    pr = ProjectProfilerService().profile_project(
                        session, proj_obj, llm_client=llm_c
                    )
                    session.commit()
                    st.session_state["profile_last_feedback"] = (
                        f"Profiled `{pr.project_slug}` ({pr.toolchain}) · "
                        f"stack={list(pr.tech_stack)} · links_created={len(pr.links_created)}"
                    )
        st.rerun()

    if pc4.button(
        "Re-profile All",
        disabled=button_disabled(st, not prof_slugs),
        use_container_width=True,
    ):
        with ui_loading_guard(st, "Profiling all projects & detecting links..."):
            llm_c = LlamaServerClient() if prof_llm else None
            res_list = ProjectProfilerService().profile_all(factory, llm_client=llm_c)
            total_links = sum(len(r.links_created) for r in res_list)
            st.session_state["profile_last_feedback"] = (
                f"Profiled {len(res_list)} project(s) · new links created: {total_links}"
            )
        st.rerun()

    with st.expander("Register New Repository"), st.form("register_project_form"):
        slug = st.text_input("Slug")
        local_path = st.text_input("Local path")
        lang = st.selectbox("Prompt language", ["en", "pt-br", "es"])
        max_tier = st.selectbox("Max tier", [0, 1, 2, 3], index=1)
        auto_profile = st.checkbox("Auto-profile repo & detect links", value=True)
        enrich_llm = st.checkbox("Enrich with LLM (local fallback)", value=False)
        if (
            st.form_submit_button(
                "Register Project",
                type="primary",
                disabled=button_disabled(st),
            )
            and slug
            and local_path
        ):
            repo = Path(local_path).expanduser().resolve()
            if repo.is_dir():
                with (
                    ui_loading_guard(st, f"Registering '{slug}' & profiling repo..."),
                    factory() as session,
                ):
                    proj_obj = ProjectRepository(session).add(
                        slug=slug,
                        name=slug,
                        local_path=str(repo),
                        venv_python_path=detect_project_venv_python(repo),
                        prompt_language=lang,
                        max_tier_allowed=int(max_tier),
                    )
                    prof_msg = ""
                    if auto_profile or enrich_llm:
                        llm_c = LlamaServerClient() if enrich_llm else None
                        pr = ProjectProfilerService().profile_project(
                            session, proj_obj, llm_client=llm_c
                        )
                        prof_msg = (
                            f" Profiled ({pr.toolchain}), stack={list(pr.tech_stack)}, "
                            f"links={len(pr.links_created)}."
                        )
                    session.commit()
                st.success(f"Registered `{slug}`.{prof_msg}")
            else:
                st.error(f"Directory not found: {repo}")
