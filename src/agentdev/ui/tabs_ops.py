"""Extracted Streamlit tabs for Queue Builder / AI Planner and Live Logs / Diff Inspector."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application import QueuePlannerService, expand_target_paths
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.infrastructure.logging_store import ExecutionLogger
from agentdev.ui.pagination import PAGE_SIZE_OPTIONS, PageMeta, paginate_sequence
from agentdev.ui.queries import ProjectSnapshot, load_recent_attempts_page


def get_pagination_state(
    st: Any,
    *,
    key_prefix: str,
    default_page_size: int = 25,
) -> tuple[int, int]:
    """Read `(page, page_size)` from `st.session_state` with safe defaults."""
    page_key = f"{key_prefix}_page"
    size_key = f"{key_prefix}_page_size"
    raw_page = st.session_state.get(page_key, 1)
    raw_size = st.session_state.get(size_key, default_page_size)
    try:
        page = max(1, int(raw_page))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(raw_size)
    except (TypeError, ValueError):
        page_size = default_page_size
    if page_size not in PAGE_SIZE_OPTIONS:
        page_size = default_page_size
    return page, page_size


def render_table_pagination(
    st: Any,
    *,
    key_prefix: str,
    meta: PageMeta,
    default_page_size: int = 25,
) -> None:
    """Render intuitive Prev/Next pagination below a table only when needed."""
    if meta.total_items == 0:
        return
    if meta.total_pages <= 1 and meta.total_items <= 10:
        st.caption(f"Showing {meta.start_item}-{meta.end_item} of {meta.total_items}")
        return

    page_key = f"{key_prefix}_page"
    size_key = f"{key_prefix}_page_size"
    size_options = list(PAGE_SIZE_OPTIONS)
    cur_size = meta.page_size if meta.page_size in size_options else default_page_size
    size_idx = size_options.index(cur_size)

    c_prev, c_info, c_next, c_size = st.columns([1, 2.5, 1, 1.5])
    if c_prev.button(
        "◀ Prev",
        disabled=meta.page <= 1,
        key=f"{key_prefix}_prev_btn",
    ):
        st.session_state[page_key] = max(1, meta.page - 1)
        st.rerun()
    c_info.caption(
        f"Showing {meta.start_item}-{meta.end_item} of {meta.total_items} "
        f"(Page {meta.page}/{meta.total_pages})"
    )
    if c_next.button(
        "Next ▶",
        disabled=meta.page >= meta.total_pages,
        key=f"{key_prefix}_next_btn",
    ):
        st.session_state[page_key] = min(meta.total_pages, meta.page + 1)
        st.rerun()
    selected_size = int(
        c_size.selectbox(
            "Rows/page",
            options=size_options,
            index=size_idx,
            label_visibility="collapsed",
            key=f"{key_prefix}_size_select",
        )
    )
    if selected_size != meta.page_size:
        st.session_state[size_key] = selected_size
        st.session_state[page_key] = 1
        st.rerun()


def render_pagination_controls(
    st: Any,
    *,
    key_prefix: str,
    default_page_size: int = 25,
) -> tuple[int, int]:
    """Legacy helper returning `(page, page_size)` from `st.session_state`."""
    return get_pagination_state(st, key_prefix=key_prefix, default_page_size=default_page_size)


def render_page_caption(st: Any, meta: PageMeta) -> None:
    """Render a compact summary showing visible range and total pages."""
    st.caption(
        f"Showing {meta.start_item}-{meta.end_item} of {meta.total_items} "
        f"(Page {meta.page}/{meta.total_pages})"
    )


def render_planner_tab(
    st: Any,
    factory: sessionmaker[Session],
    portfolio: list[ProjectSnapshot],
) -> None:
    """Render manual goal creation and AI/deterministic queue planner tab."""
    if not portfolio:
        st.info("Register a project in the Portfolio tab first.")
        return

    slugs = [p.slug for p in portfolio]
    st.caption("Queue targeted work manually or let the AST/LLM planner propose prioritized tasks.")
    tab_manual, tab_ai = st.tabs(["Manual Goal", "AI Queue Planner"])
    with tab_manual, st.form("manual_goal_form"):
        slug = st.selectbox("Project", slugs, key="manual_proj")
        g_type = st.selectbox(
            "Task Type",
            [
                "context",
                "lint-fix",
                "docstrings",
                "coverage-tests",
                "docs-draft",
                "bugfix",
                "refactor",
            ],
        )
        target = st.text_input("Target file or directory", value="src")
        group = st.text_input("Branch group", value="default")
        push_pr = st.checkbox("Push branch & open Draft PR", value=False)
        submitted = st.form_submit_button("Enqueue Goal", type="primary")
        if submitted:
            with factory() as session:
                proj = ProjectRepository(session).get_by_slug(slug)
                if proj is not None:
                    targets = (
                        expand_target_paths(Path(proj.local_path), target)
                        if g_type in ("lint-fix", "docstrings", "coverage-tests")
                        else [target]
                    )
                    goal = GoalRepository(session).create(
                        project_id=proj.id,
                        title=f"{g_type} on {target}",
                        goal_type=g_type,
                        branch_group_slug=group,
                        base_branch=proj.default_branch,
                        push_and_pr=push_pr,
                    )
                    t_repo = TaskRepository(session)
                    for idx, rel in enumerate(targets):
                        t_repo.create(
                            goal.id,
                            proj.id,
                            g_type,
                            rel,
                            state=TaskState.READY.value,
                            priority=100 + idx,
                        )
                    session.commit()
                    st.success(f"Enqueued goal #{goal.id} with {len(targets)} task(s).")

    with tab_ai:
        p_slug = st.selectbox("Project to analyze", slugs, key="plan_proj")
        p_scope = st.text_input("Scope directory", value="src", key="plan_scope")
        p_obj = st.text_input("Planning objective (optional)", value="", key="plan_obj")
        use_llm = st.checkbox("Use LLM planner (with Tier 0 fallback)", value=False)
        llm_url = st.text_input("Planner LLM Base URL", value=DEFAULT_LLAMA_BASE_URL)
        llm_model = st.text_input("Planner LLM Model", value="local-model")
        if st.button("Analyze & Propose Queue", type="primary"):
            with factory() as session:
                proj = ProjectRepository(session).get_by_slug(p_slug)
                if proj is not None:
                    planner = QueuePlannerService()
                    if use_llm:
                        client = LlamaServerClient(base_url=llm_url, model=llm_model)
                        proposals = planner.propose_with_llm(
                            Path(proj.local_path), client, scope=p_scope, objective=p_obj
                        )
                    else:
                        proposals = planner.propose_deterministic(
                            Path(proj.local_path), scope=p_scope
                        )
                    st.session_state["last_proposals"] = (p_slug, p_scope, proposals)

        cached = st.session_state.get("last_proposals")
        if cached:
            c_slug, c_scope, proposals = cached
            p_page, p_size = get_pagination_state(
                st,
                key_prefix="planner_proposals",
                default_page_size=25,
            )
            page_rows, meta = paginate_sequence(proposals, page=p_page, page_size=p_size)
            st.dataframe([asdict(p) for p in page_rows], use_container_width=True, hide_index=True)
            render_table_pagination(
                st,
                key_prefix="planner_proposals",
                meta=meta,
                default_page_size=25,
            )
            if st.button("Enqueue Proposed Queue", type="primary"):
                with factory() as session:
                    proj = ProjectRepository(session).get_by_slug(c_slug)
                    if proj is not None:
                        gid, tids = QueuePlannerService().enqueue_proposals(
                            session,
                            proj,
                            proposals,
                            title=f"AI-planned queue on {c_scope}",
                        )
                        session.commit()
                        st.success(f"Enqueued goal #{gid} with {len(tids)} task(s).")


def render_logs_and_diffs_tab(
    st: Any,
    factory: sessionmaker[Session],
    logs_dir: Path,
) -> None:
    """Render live worker/task logs viewer and Attempt Diff / Gate Inspector."""
    logger = ExecutionLogger(logs_dir)
    available = logger.list_logs()

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Worker Logs")
        if available["workers"]:
            sel_w = st.selectbox("Worker", available["workers"], key="logs_worker_select")
            st.code(logger.read_worker_log(sel_w, lines=120) or "(empty)", language="log")
        else:
            st.info("No worker logs recorded yet.")
    with c2:
        st.subheader("Task Logs")
        if available["tasks"]:
            sel_t = st.selectbox("Task ID", available["tasks"], key="logs_task_select")
            st.code(logger.read_task_log(int(sel_t), lines=120) or "(empty)", language="log")
        else:
            st.info("No task logs recorded yet.")

    st.divider()
    st.subheader("Recent Attempts — Diff & Gate Inspector")
    filter_tid = int(
        st.number_input(
            "Filter by Task ID (0 = all)",
            min_value=0,
            step=1,
            value=0,
            key="attempts_filter_task_id",
        )
    )
    a_page, a_size = get_pagination_state(
        st,
        key_prefix="attempts_list",
        default_page_size=10,
    )
    with factory() as session:
        attempts, meta = load_recent_attempts_page(
            session,
            page=a_page,
            page_size=a_size,
            task_id=filter_tid if filter_tid > 0 else None,
        )
    if not attempts:
        st.info("No execution attempts recorded yet.")
        return
    for att in attempts:
        header = (
            f"Attempt #{att.attempt_id} · Task #{att.task_id} (try {att.attempt_no}, "
            f"T{att.tier}, {att.edit_strategy}) — {att.outcome}"
        )
        with st.expander(header):
            st.write(
                f"Decision: `{att.reflection_decision}` · "
                f"Duration: `{att.duration_ms}ms` · Diff lines: `{att.diff_lines_changed}`"
            )
            if att.error_summary:
                st.error(att.error_summary)
            if att.diff_unified:
                st.code(att.diff_unified, language="diff")
            for g in att.gates:
                status = "PASS" if g.passed else "FAIL"
                st.write(
                    f"- Gate `{g.gate_name}`: **{status}** "
                    f"(exit={g.exit_code}, {g.duration_ms}ms)"
                )
                if g.stderr_excerpt:
                    st.code(g.stderr_excerpt, language="text")
    render_table_pagination(st, key_prefix="attempts_list", meta=meta, default_page_size=10)
