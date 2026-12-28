"""Pluggable Streamlit workspace for Dependency Graph, Persona Council & Flow Builder."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentdev.application import FlowPlannerService, FlowRunner, PrReviewCouncilService
from agentdev.application.council import PersonaCouncilService
from agentdev.domain.council import CouncilDeliveryMode, ProjectRelation
from agentdev.domain.flows import flow_definition_to_dict, validate_flow_definition
from agentdev.infrastructure.db.models import GitDeliveryORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_council import ProjectLinkRepository
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.ui.graph_state import (
    build_project_graph_snapshot,
    load_council_sessions_page,
    load_project_links_page,
    render_project_graph_svg,
)
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.playbook_view import render_playbook_studio_tab
from agentdev.ui.tabs_ops import get_pagination_state, render_table_pagination


def _render_pr_review_card(st: Any, factory: sessionmaker[Session], logs_dir: Path) -> None:
    with factory() as session:
        deliveries = list(
            session.scalars(select(GitDeliveryORM).order_by(GitDeliveryORM.id.desc()).limit(30))
        )
    with st.container(border=True):
        st.markdown("**PR Review Council (Software Factory)**")
        if not deliveries:
            st.caption("No active git deliveries found yet.")
            return
        options = {
            d.id: f"#{d.id} · goal={d.goal_id} · {d.branch_name} ({d.status})"
            for d in deliveries
        }
        c1, c2, c3, c4 = st.columns([3, 1, 1, 1.4])
        sel_id = c1.selectbox(
            "Delivery", list(options.keys()), format_func=lambda i: options[i], key="pr_rev_deliv"
        )
        post_c = c2.checkbox("Post Comment", value=True, key="pr_rev_comment")
        dry_r = c3.checkbox("Dry Run", value=False, key="pr_rev_dry")
        if c4.button(
            "Run PR Review", type="primary", key="pr_rev_btn", disabled=button_disabled(st)
        ):
            with ui_loading_guard(st, f"Running PR Review Council for delivery #{sel_id}..."):
                res = PrReviewCouncilService(factory, logs_dir=logs_dir).run_for_delivery(
                    int(sel_id), post_comment=post_c, dry_run=dry_r
                )
            st.success(
                f"Council #{res.council_session_id}: {res.verdict} "
                f"(status={res.delivery_status}, comment={res.comment_mode})"
            )
            st.rerun()


def _render_council_session_panel(
    st: Any,
    factory: sessionmaker[Session],
    logs_dir: Path,
    slugs: list[str],
) -> None:
    _render_pr_review_card(st, factory, logs_dir)
    if len(slugs) >= 2:
        with st.form("run_council_form"):
            r1, r2 = st.columns(2)
            init_slug = r1.selectbox("Initiator project (--from)", slugs, key="gc_c_init")
            subj_slug = r2.selectbox(
                "Subject project (--about)", slugs, index=1, key="gc_c_subj"
            )
            consult = st.multiselect(
                "Consult peer projects (empty = auto-discover from graph)",
                options=slugs,
                key="gc_c_consult",
            )
            topic = st.text_input("Topic", key="gc_c_topic")
            objective = st.text_area("Objective / Gap description (optional)", key="gc_c_obj")
            r3, r4 = st.columns(2)
            delivery = r3.selectbox(
                "Delivery mode",
                [m.value for m in CouncilDeliveryMode],
                index=0,
                key="gc_c_delivery",
            )
            max_turns = int(
                r4.number_input("Max turns", min_value=2, max_value=6, value=4, key="gc_c_turns")
            )
            use_llm = st.checkbox(
                "Use LLM (unchecked = fast Tier 0 deterministic)",
                value=False,
                key="gc_c_use_llm",
            )
            l1, l2, l3 = st.columns(3)
            base_url = l1.text_input("LLM Base URL", value=DEFAULT_LLAMA_BASE_URL, key="gc_c_url")
            model = l2.text_input("Model", value="local-model", key="gc_c_model")
            cloud_san = l3.checkbox("Sanitize for Cloud", value=False, key="gc_c_cloud")
            if st.form_submit_button(
                "Run Persona Council",
                type="primary",
                disabled=button_disabled(st),
            ):
                if not topic.strip():
                    st.error("Topic is required.")
                else:
                    llm = LlamaServerClient(base_url=base_url, model=model) if use_llm else None
                    tier = (2 if cloud_san else 1) if use_llm else 0
                    with ui_loading_guard(st, "Running Persona Council..."):
                        sess = PersonaCouncilService(factory, logs_dir=logs_dir).run_council(
                            initiator_slug=init_slug,
                            subject_slug=subj_slug,
                            topic=topic.strip(),
                            objective=objective.strip(),
                            consult_slugs=tuple(consult),
                            delivery_mode=CouncilDeliveryMode(delivery),
                            max_turns=max_turns,
                            llm_client=llm,
                            cloud_sanitize=cloud_san,
                            tier=tier,
                            model=model if use_llm else "tier0-deterministic",
                        )
                    st.success(f"Council #{sess.id} finished with status `{sess.status}`.")
                    st.rerun()
    else:
        st.info("Register at least two projects to run a Persona Council.")

    st.divider()
    st.subheader("Council Sessions & HITL Apply")
    s_page, s_size = get_pagination_state(st, key_prefix="council_sessions", default_page_size=10)
    with factory() as session:
        sessions, s_meta = load_council_sessions_page(session, page=s_page, page_size=s_size)
    if not sessions:
        st.info("No Persona Council sessions recorded yet.")
        return

    for row in sessions:
        header = (
            f"Council #{row.session_id} — {row.initiator_slug} -> {row.subject_slug} "
            f"| {row.status} | {row.topic} (tokens={row.total_tokens})"
        )
        with st.expander(header):
            st.caption(
                f"Delivery: `{row.delivery_mode}` · Tier: `T{row.tier}` · Model: `{row.model}`"
            )
            for msg in row.messages:
                with st.container(border=True):
                    st.markdown(
                        f"**Turn {msg.turn_no} · {msg.persona_role} "
                        f"(`{msg.speaker_slug}`) — `{msg.position}`**"
                    )
                    st.caption(msg.summary)
            if row.synthesis_markdown:
                st.markdown(row.synthesis_markdown)
            b1, b2 = st.columns(2)
            if b1.button(
                "Apply as PLANNED Goals",
                key=f"gc_apply_p_{row.session_id}",
                disabled=button_disabled(st),
            ):
                with ui_loading_guard(
                    st, f"Applying Council #{row.session_id} as PLANNED goals..."
                ):
                    ids = PersonaCouncilService(factory, logs_dir=logs_dir).apply_session(
                        row.session_id,
                        mode=CouncilDeliveryMode.ENQUEUE_PLANNED,
                    )
                st.success(f"Created PLANNED goal(s): {ids}")
                st.rerun()
            if b2.button(
                "Apply as READY Goals",
                type="primary",
                key=f"gc_apply_r_{row.session_id}",
                disabled=button_disabled(st),
            ):
                with ui_loading_guard(
                    st, f"Applying Council #{row.session_id} as READY goals..."
                ):
                    ids = PersonaCouncilService(factory, logs_dir=logs_dir).apply_session(
                        row.session_id,
                        mode=CouncilDeliveryMode.ENQUEUE_READY,
                    )
                st.success(f"Created READY goal(s): {ids}")
                st.rerun()
    render_table_pagination(st, key_prefix="council_sessions", meta=s_meta, default_page_size=10)


def render_graph_and_council_page(
    st: Any,
    factory: sessionmaker[Session],
    logs_dir: Path,
) -> None:
    """Render Deliberate workspace (`Sessions`, `Dependency Graph`, and `Flows`)."""
    import streamlit.components.v1 as components

    top_c1, top_c2 = st.columns([4, 1])
    top_c1.caption(
        "Run structured Persona Councils or Team Playbooks, manage cross-project "
        "dependencies, and design declarative flows."
    )
    if top_c2.button("Refresh", key="gc_manual_refresh", disabled=button_disabled(st)):
        with ui_loading_guard(st, "Refreshing deliberate view..."):
            st.rerun()

    with factory() as session:
        snapshot = build_project_graph_snapshot(session)
        slugs = [n.slug for n in snapshot.nodes]

    tab_sessions, tab_graph, tab_flow = st.tabs(["Sessions", "Dependency Graph", "Flows"])

    with tab_sessions:
        session_mode = st.radio(
            "Session Template",
            ["Cross-Project Review (Council)", "Team Playbook & Free-Chat Demo"],
            horizontal=True,
            key="delib_session_template",
        )
        if session_mode == "Cross-Project Review (Council)":
            _render_council_session_panel(st, factory, logs_dir, slugs)
        else:
            render_playbook_studio_tab(st, factory, logs_dir, logs_dir.parent / "skills")

    with tab_graph:
        components.html(render_project_graph_svg(snapshot), height=415, scrolling=False)
        left, right = st.columns([1, 1.4])
        with left:
            if len(slugs) >= 2:
                with st.form("add_project_link_form"):
                    st.markdown("**Add Project Link**")
                    src_slug = st.selectbox("Source project", slugs, key="gc_link_src")
                    relation = st.selectbox(
                        "Relation",
                        [r.value for r in ProjectRelation],
                        key="gc_link_rel",
                    )
                    tgt_slug = st.selectbox("Target project", slugs, index=1, key="gc_link_tgt")
                    notes = st.text_input("Notes (optional)", key="gc_link_notes")
                    if st.form_submit_button(
                        "Create Link",
                        type="primary",
                        disabled=button_disabled(st),
                    ):
                        if src_slug == tgt_slug:
                            st.error("Source and target projects must be different.")
                        else:
                            try:
                                with (
                                    ui_loading_guard(st, f"Linking {src_slug} -> {tgt_slug}..."),
                                    factory() as session,
                                ):
                                    p_repo = ProjectRepository(session)
                                    src = p_repo.get_by_slug(src_slug)
                                    tgt = p_repo.get_by_slug(tgt_slug)
                                    if src is not None and tgt is not None:
                                        ProjectLinkRepository(session).add_link(
                                            src.id,
                                            tgt.id,
                                            relation,
                                            notes=notes.strip() or None,
                                        )
                                        session.commit()
                                st.success(f"Linked `{src_slug}` --[{relation}]--> `{tgt_slug}`.")
                                st.rerun()
                            except IntegrityError:
                                st.error("This project link already exists.")
            else:
                st.info("Register at least two projects in Projects & Queue to create links.")

        with right:
            st.markdown("**Configured Links**")
            l_page, l_size = get_pagination_state(st, key_prefix="gc_links", default_page_size=10)
            with factory() as session:
                link_rows, link_meta = load_project_links_page(
                    session, page=l_page, page_size=l_size
                )
            if link_rows:
                st.dataframe(
                    [asdict(r) for r in link_rows], use_container_width=True, hide_index=True
                )
                render_table_pagination(
                    st, key_prefix="gc_links", meta=link_meta, default_page_size=10
                )
                d1, d2 = st.columns([1, 2])
                del_id = int(
                    d1.number_input("Link ID", min_value=1, step=1, value=1, key="gc_del_id")
                )
                if d2.button("Delete Link", key="gc_del_btn", disabled=button_disabled(st)):
                    with (
                        ui_loading_guard(st, f"Deleting link #{del_id}..."),
                        factory() as session,
                    ):
                        deleted = ProjectLinkRepository(session).delete_link(del_id)
                        session.commit()
                    if deleted:
                        st.success(f"Deleted link #{del_id}.")
                        st.rerun()
                    else:
                        st.warning(f"Link #{del_id} not found.")
            else:
                st.info("No project links configured yet.")

    with tab_flow:
        if len(slugs) >= 2:
            with st.form("flow_builder_form"):
                f1, f2 = st.columns(2)
                f_init = f1.selectbox("Initiator (--from)", slugs, key="fb_init")
                f_subj = f2.selectbox("Subject (--about)", slugs, index=1, key="fb_subj")
                f_obj = st.text_input("Flow objective (optional)", key="fb_obj")
                f3, f4, f5, f6 = st.columns(4)
                f_hitl = f3.checkbox("Require HITL Gate", value=True, key="fb_hitl")
                f_ripple = f4.checkbox("Include Ripple Tests", value=True, key="fb_ripple")
                f_llm = f5.checkbox("Use LLM planner", value=False, key="fb_use_llm")
                f_cloud = f6.checkbox("Sanitize for Cloud", value=False, key="fb_cloud")
                u1, u2 = st.columns(2)
                f_url = u1.text_input(
                    "Planner Base URL", value=DEFAULT_LLAMA_BASE_URL, key="fb_url"
                )
                f_model = u2.text_input("Planner Model", value="local-model", key="fb_model")
                if st.form_submit_button(
                    "Propose Flow",
                    type="primary",
                    disabled=button_disabled(st),
                ):
                    planner = FlowPlannerService()
                    with (
                        ui_loading_guard(st, "Designing declarative flow..."),
                        factory() as session,
                    ):
                        if f_llm:
                            client = LlamaServerClient(base_url=f_url, model=f_model)
                            defn = planner.propose_with_llm(
                                session,
                                client,
                                initiator_slug=f_init,
                                subject_slug=f_subj,
                                objective=f_obj.strip(),
                                require_hitl=f_hitl,
                                include_ripple=f_ripple,
                                cloud_sanitize=f_cloud,
                            )
                        else:
                            defn = planner.propose_deterministic(
                                session,
                                initiator_slug=f_init,
                                subject_slug=f_subj,
                                objective=f_obj.strip(),
                                require_hitl=f_hitl,
                                include_ripple=f_ripple,
                            )
                    st.session_state["last_proposed_flow"] = flow_definition_to_dict(defn)

            cached_flow = st.session_state.get("last_proposed_flow")
            if isinstance(cached_flow, dict):
                rendered = json.dumps(cached_flow, indent=2)
                st.code(rendered, language="json")
                default_name = f"flows/{cached_flow.get('name', 'proposed-flow')}.json"
                out_path_str = st.text_input("Save path", value=default_name, key="fb_save_path")
                a1, a2 = st.columns(2)
                if a1.button("Save Flow JSON", key="fb_save_btn", disabled=button_disabled(st)):
                    with ui_loading_guard(st, f"Saving flow JSON to {out_path_str}..."):
                        out_p = Path(out_path_str).expanduser()
                        out_p.parent.mkdir(parents=True, exist_ok=True)
                        out_p.write_text(rendered + "\n", encoding="utf-8", newline="\n")
                    st.success(f"Saved flow JSON to `{out_p}`.")
                if a2.button(
                    "Run Flow Now",
                    type="primary",
                    key="fb_run_btn",
                    disabled=button_disabled(st),
                ):
                    with ui_loading_guard(st, "Executing declarative flow..."):
                        defn_run = validate_flow_definition(cached_flow)
                        run_obj = FlowRunner(factory, logs_dir=logs_dir).run_flow(defn_run)
                    st.success(f"Flow #{run_obj.id} started -> status `{run_obj.status}`.")
        else:
            st.info("Register at least two projects to propose a cross-project flow.")
