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


def render_pagination_controls(
    st: Any,
    *,
    key_prefix: str,
    default_page_size: int = 25,
) -> tuple[int, int]:
    """Render compact Page + Rows/page controls with stable keys across auto-refresh."""
    size_options = list(PAGE_SIZE_OPTIONS)
    default_idx = (
        size_options.index(default_page_size)
        if default_page_size in size_options
        else 1
    )
    c_page, c_size, _ = st.columns([1, 1, 4])
    page = int(
        c_page.number_input(
            "Page",
            min_value=1,
            step=1,
            value=1,
            key=f"{key_prefix}_page",
        )
    )
    page_size = int(
        c_size.selectbox(
            "Rows/page",
            options=size_options,
            index=default_idx,
            key=f"{key_prefix}_page_size",
        )
    )
    return page, page_size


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
    st.subheader("Manual Goal & Directory Queue")
    with st.form("manual_goal_form"):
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
        submitted = st.form_submit_button("Enqueue Goal")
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

    st.divider()
    st.subheader("AI & Deterministic Queue Planner")
    p_slug = st.selectbox("Project to analyze", slugs, key="plan_proj")
    p_scope = st.text_input("Scope directory", value="src", key="plan_scope")
    p_obj = st.text_input("Planning objective (optional)", value="", key="plan_obj")
    use_llm = st.checkbox("Use LLM planner (with Tier 0 fallback)", value=False)
    llm_url = st.text_input("Planner LLM Base URL", value=DEFAULT_LLAMA_BASE_URL)
    llm_model = st.text_input("Planner LLM Model", value="local-model")
    if st.button("Analyze & Propose Queue"):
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
                    proposals = planner.propose_deterministic(Path(proj.local_path), scope=p_scope)
                st.session_state["last_proposals"] = (p_slug, p_scope, proposals)

    cached = st.session_state.get("last_proposals")
    if cached:
        c_slug, c_scope, proposals = cached
        p_page, p_size = render_pagination_controls(
            st,
            key_prefix="planner_proposals",
            default_page_size=25,
        )
        page_rows, meta = paginate_sequence(proposals, page=p_page, page_size=p_size)
        render_page_caption(st, meta)
        st.dataframe([asdict(p) for p in page_rows], use_container_width=True)
        if st.button("Enqueue Proposed Queue"):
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
    a_page, a_size = render_pagination_controls(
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
    render_page_caption(st, meta)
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
