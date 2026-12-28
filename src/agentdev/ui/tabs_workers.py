"""Streamlit `Ops & Settings -> Workers` tab for spawning, stopping, unlocking, and deleting."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.branch_locks import BranchLockService
from agentdev.application.env_lifecycle import EnvLifecycleService
from agentdev.application.worker_lifecycle import (
    delete_worker_record,
    request_stop_worker,
    spawn_local_worker,
)
from agentdev.application.worker_recovery import is_local_pid_alive, unlock_worker
from agentdev.domain.personas import list_persona_preset_ids
from agentdev.domain.runtime import (
    DEFAULT_HARDWARE_PRESET,
    RuntimeMode,
    list_hardware_preset_ids,
)
from agentdev.infrastructure.db.models import ProjectORM
from agentdev.ui.loading import button_disabled, ui_loading_guard
from agentdev.ui.queries import WorkerSnapshot, load_workers


def _pid_state_label(w: WorkerSnapshot) -> str:
    if w.pid_alive is None:
        return f"REMOTE ({w.pid})"
    return f"ALIVE ({w.pid})" if w.pid_alive else f"DEAD ({w.pid})"


def _render_branch_locks_section(
    st: Any,
    factory: sessionmaker[Session],
    home_dir: Path,
) -> None:
    """Render Active Branch & Worktree Locks table with manual release controls."""
    st.divider()
    st.markdown("**Active Branch & Worktree Locks**")
    lock_svc = BranchLockService(factory, worktrees_root=home_dir / "worktrees")
    locks = lock_svc.list_active_locks()
    if not locks:
        st.info("No active branch or worktree locks.")
        return
    with factory() as session:
        slug_map = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}
    lock_rows = []
    for lk in locks:
        alive = is_local_pid_alive(lk.hostname, lk.pid)
        pid_state = "REMOTE" if alive is None else ("ALIVE" if alive else "DEAD")
        lock_rows.append(
            {
                "lock_id": lk.lock_id,
                "project": slug_map.get(lk.project_id, str(lk.project_id)),
                "branch": lk.branch_name,
                "worker_id": lk.worker_id,
                "pid_state": f"{pid_state} ({lk.pid})",
                "goal_id": lk.goal_id if lk.goal_id is not None else "-",
                "expires_at": lk.lease_expires_at.strftime("%Y-%m-%d %H:%M:%S"),
                "reason": lk.reason,
            }
        )
    st.dataframe(lock_rows, width="stretch", hide_index=True)
    for lk in locks:
        if lk.lock_id is None:
            continue
        slug = slug_map.get(lk.project_id, str(lk.project_id))
        with st.container(border=True):
            c_info, c_chk, c_btn = st.columns([3, 1, 1])
            c_info.markdown(
                f"**Lock #{lk.lock_id}** · `{slug}` · `{lk.branch_name}` · "
                f"worker `{lk.worker_id}` · pid `{lk.pid}` · reason `{lk.reason}`"
            )
            force_live = bool(c_chk.checkbox("Force break live PID", key=f"bl_force_{lk.lock_id}"))
            if c_btn.button(
                "Release Lock", key=f"bl_rel_{lk.lock_id}", disabled=button_disabled(st)
            ):
                with ui_loading_guard(st, f"Releasing lock #{lk.lock_id}..."):
                    rel = lock_svc.force_release_by_id(lk.lock_id, force_live=force_live)
                if rel.released:
                    st.session_state["workers_mgr_feedback"] = rel.detail
                    st.rerun()
                else:
                    st.error(rel.detail)


def _render_runtime_envs_section(
    st: Any,
    factory: sessionmaker[Session],
    home_dir: Path,
) -> None:
    """Render Active Ephemeral Environments table with stop and orphan-GC controls."""
    st.divider()
    st.markdown("**Active Ephemeral Environments**")
    env_svc = EnvLifecycleService(factory, runtime_root=home_dir)
    envs = env_svc.list_environments(active_only=True)
    if st.button("Cleanup Orphans", key="env_gc_orphans", disabled=button_disabled(st)):
        with ui_loading_guard(st, "Cleaning orphaned environments..."):
            cleaned = env_svc.cleanup_orphaned_envs()
        st.session_state["workers_mgr_feedback"] = f"Cleaned {len(cleaned)} orphaned env(s)."
        st.rerun()
    if not envs:
        st.info("No active ephemeral environments.")
        return
    with factory() as session:
        slug_map = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}
    env_rows = []
    for env_row in envs:
        alive = is_local_pid_alive(env_row.hostname, env_row.pid)
        pid_state = "REMOTE" if alive is None else ("ALIVE" if alive else "DEAD")
        env_rows.append(
            {
                "env_id": env_row.id,
                "project": slug_map.get(env_row.project_id, str(env_row.project_id)),
                "goal_id": env_row.goal_id if env_row.goal_id is not None else "-",
                "status": env_row.status,
                "port": env_row.port,
                "base_url": env_row.base_url,
                "pid_state": f"{pid_state} ({env_row.pid})",
                "expires_at": (
                    env_row.expires_at.strftime("%Y-%m-%d %H:%M:%S")
                    if env_row.expires_at is not None
                    else "-"
                ),
            }
        )
    st.dataframe(env_rows, width="stretch", hide_index=True)
    for env_row in envs:
        slug = slug_map.get(env_row.project_id, str(env_row.project_id))
        with st.container(border=True):
            c_info, c_chk, c_btn = st.columns([3, 1, 1])
            c_info.markdown(
                f"**Env #{env_row.id}** · `{slug}` · `{env_row.status}` · "
                f"`{env_row.base_url}` · pid `{env_row.pid}`"
            )
            force_stop = bool(c_chk.checkbox("Force stop", key=f"env_force_{env_row.id}"))
            if c_btn.button(
                "Stop & Clean Env", key=f"env_stop_{env_row.id}", disabled=button_disabled(st)
            ):
                with ui_loading_guard(st, f"Stopping env #{env_row.id}..."):
                    res = env_svc.env_down(env_row.id, force=force_stop)
                if res.stopped:
                    st.session_state["workers_mgr_feedback"] = res.detail
                    st.rerun()
                else:
                    st.error(res.detail)


def render_workers_manager_tab(
    st: Any,
    factory: sessionmaker[Session],
    home_dir: Path,
    logs_dir: Path,
) -> None:
    """Render local Worker Lifecycle manager (spawn, STOP IPC, unlock, and delete)."""
    if fb := st.session_state.pop("workers_mgr_feedback", None):
        st.success(fb)
    st.caption(
        "Spawn detached local workers, signal graceful `STOP` over SQLite WAL IPC, "
        "unlock stuck tasks, or remove dead worker records."
    )

    with st.form("spawn_local_worker_form"):
        st.markdown("**Spawn Local Worker**")
        c1, c2, c3 = st.columns(3)
        role_opts = ["(none)", *list_persona_preset_ids()]
        role_choice = str(c1.selectbox("Role preset", role_opts, key="wm_spawn_role"))
        custom_id = str(c2.text_input("Worker ID (optional)", value="", key="wm_spawn_id"))
        parallel = int(c3.number_input("Parallel slots", min_value=1, max_value=8, value=1))

        c4, c5, c6 = st.columns(3)
        cooldown = float(c4.number_input("Cooldown (s)", min_value=0, max_value=600, value=20))
        rt_mode = str(c5.selectbox("Runtime mode", [m.value for m in RuntimeMode], key="wm_rt"))
        presets = list_hardware_preset_ids()
        default_idx = (
            presets.index(DEFAULT_HARDWARE_PRESET) if DEFAULT_HARDWARE_PRESET in presets else 0
        )
        hw_preset = str(c6.selectbox("Hardware preset", presets, index=default_idx, key="wm_hw"))

        if st.form_submit_button(
            "Spawn Local Worker", type="primary", disabled=button_disabled(st)
        ):
            with ui_loading_guard(st, "Spawning detached local worker..."):
                res = spawn_local_worker(
                    home_dir,
                    role_id=None if role_choice == "(none)" else role_choice,
                    worker_id=custom_id.strip() or None,
                    parallel_slots=parallel,
                    cooldown_seconds=cooldown,
                    runtime_mode=rt_mode,
                    hw_preset=hw_preset,
                )
            st.session_state["workers_mgr_feedback"] = (
                f"Spawned worker `{res.worker_id}` (PID {res.pid}) -> `{res.log_path.name}`."
            )
            st.rerun()

    st.divider()
    st.markdown("**Registered & Live Workers**")
    with factory() as session:
        workers = load_workers(session)
    if not workers:
        st.info("No workers registered yet. Spawn a local worker above.")
        _render_branch_locks_section(st, factory, home_dir)
        _render_runtime_envs_section(st, factory, home_dir)
        return

    rows = [
        {
            "worker_id": w.worker_id,
            "status": w.status,
            "role": w.role_id or "-",
            "runtime_state": w.runtime_state,
            "active_model": w.active_model_profile_id or "-",
            "pid_state": _pid_state_label(w),
            "heartbeat": w.last_heartbeat_at.strftime("%Y-%m-%d %H:%M:%S"),
            "parallel": w.parallel_slots,
            "active_task": w.active_task_summary or "-",
        }
        for w in workers
    ]
    st.dataframe(rows, width="stretch", hide_index=True)

    for w in workers:
        pid_badge = _pid_state_label(w)
        stale_tag = " · STALE?" if w.is_stale else ""
        with st.container(border=True):
            st.markdown(
                f"**{w.worker_id}** · `{w.status}` · role `{w.role_id or '-'}` · "
                f"`{w.runtime_state}` · model `{w.active_model_profile_id or '-'}` · "
                f"`{pid_badge}` · hb `{w.last_heartbeat_at.strftime('%H:%M:%S')}`{stale_tag}"
            )
            b1, b2, b3 = st.columns(3)
            if b1.button(
                "Stop (graceful)", key=f"wm_stop_{w.worker_id}", disabled=button_disabled(st)
            ):
                with ui_loading_guard(st, f"Sending STOP IPC to '{w.worker_id}'..."):
                    cmd_id = request_stop_worker(factory, w.worker_id)
                st.session_state["workers_mgr_feedback"] = (
                    f"Queued STOP command #{cmd_id} for `{w.worker_id}`."
                )
                st.rerun()

            force_del = bool(b2.checkbox("Force kill if alive", key=f"wm_force_{w.worker_id}"))
            if b2.button(
                "Delete record", key=f"wm_del_{w.worker_id}", disabled=button_disabled(st)
            ):
                try:
                    with ui_loading_guard(st, f"Deleting worker record '{w.worker_id}'..."):
                        deleted = delete_worker_record(
                            factory, w.worker_id, force=force_del, logs_dir=logs_dir
                        )
                    st.session_state["workers_mgr_feedback"] = (
                        f"Deleted worker `{w.worker_id}`."
                        if deleted
                        else f"Worker `{w.worker_id}` was already removed."
                    )
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

            unlock_act = str(
                b3.selectbox(
                    "Unlock task action",
                    ["requeue", "fail"],
                    key=f"wm_uact_{w.worker_id}",
                    label_visibility="collapsed",
                )
            )
            if b3.button("Unlock", key=f"wm_unlock_{w.worker_id}", disabled=button_disabled(st)):
                action_lit: Literal["requeue", "fail"] = (
                    "fail" if unlock_act == "fail" else "requeue"
                )
                with ui_loading_guard(st, f"Unlocking worker '{w.worker_id}'..."):
                    unlock_res = unlock_worker(
                        factory, w.worker_id, task_action=action_lit,
                        force_kill=force_del, logs_dir=logs_dir,
                    )
                st.session_state["workers_mgr_feedback"] = unlock_res.note
                st.rerun()

    _render_branch_locks_section(st, factory, home_dir)
    _render_runtime_envs_section(st, factory, home_dir)
