"""Extracted Streamlit tab for Registered Projects, profiling, and repository onboarding."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.project_profiler import ProjectProfilerService
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import detect_project_venv_python
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.pagination import paginate_sequence
from agentdev.ui.queries import load_portfolio_snapshot
from agentdev.ui.tabs_ops import get_pagination_state, render_table_pagination

_TIER_LABELS: dict[int, str] = {
    0: "0 — Tier 0 (Deterministic)",
    1: "1 — Tier 1 (Local LLM · $0)",
    2: "2 — Tier 2 (Cloud Free/Budget)",
    3: "3 — Tier 3 (Frontier · HITL)",
}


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
        portfolio = load_portfolio_snapshot(session)
    prof_slugs = [p.slug for p in portfolio]
    tier_by_slug = {p.slug: p.max_tier_allowed for p in portfolio}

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

    with st.container(border=True):
        st.markdown("**Project Escalation Policy (`max_tier_allowed`)**")
        t1, t2, t3 = st.columns([2, 2.5, 1.5])
        sel_tier_slug = t1.selectbox(
            "Project",
            prof_slugs or ["(none)"],
            key="tier_edit_slug",
            format_func=lambda s: f"{s} (T{tier_by_slug[s]})" if s in tier_by_slug else s,
            label_visibility="collapsed",
        )
        cur_tier = min(3, max(0, int(tier_by_slug.get(sel_tier_slug, 1))))
        new_tier = int(
            t2.selectbox(
                "Max tier",
                options=[0, 1, 2, 3],
                index=cur_tier,
                format_func=lambda v: _TIER_LABELS.get(int(v), str(v)),
                key=f"tier_edit_val_{sel_tier_slug}",
                label_visibility="collapsed",
            )
        )
        if t3.button(
            "Save Max Tier",
            disabled=button_disabled(st, not prof_slugs),
            use_container_width=True,
            key="save_max_tier_btn",
        ):
            with ui_loading_guard(st, f"Updating max tier for '{sel_tier_slug}' to T{new_tier}..."):

                def _update_tier() -> None:
                    with factory() as session:
                        ProjectRepository(session).update_max_tier(sel_tier_slug, new_tier)
                        session.commit()

                run_with_sqlite_retry(_update_tier)
                st.session_state["profile_last_feedback"] = (
                    f"Updated `{sel_tier_slug}` max_tier_allowed -> `T{new_tier}` "
                    "(effective on next task)."
                )
            st.rerun()
        if new_tier >= 2:
            st.caption(
                "Tier 2/3 requires `AGENTDEV_TIER2_*` / `AGENTDEV_TIER3_*` env vars and mandatory "
                "`sanitize_for_cloud` redaction. Tier 3 still requires HITL approval when "
                "`tier3_auto_budget_micro_usd == 0`."
            )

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
