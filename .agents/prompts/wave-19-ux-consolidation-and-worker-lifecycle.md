# Wave 19 — `v0.19.0`: 4-Workspace UX Consolidation, Unified Sessions & Worker Lifecycle

- **Spec:** [`specs/019-ux-consolidation-and-worker-lifecycle-spec.md`](../../specs/019-ux-consolidation-and-worker-lifecycle-spec.md)
- **ADR:** `ADR-015` in [`docs/ARCHITECTURE_DECISIONS.md`](../../docs/ARCHITECTURE_DECISIONS.md)
- **Scope:**
  - Bump version `0.18.0` -> `0.19.0` (`pyproject.toml`, `src/agentdev/__init__.py`) and register spec `019` in `test_version_consistency_and_specs_governance`.
  - Add `application/worker_lifecycle.py` (`SpawnWorkerResult`, `spawn_local_worker`, `request_stop_worker`, `delete_worker_record`), `"STOP"` IPC handling in `application/control.py` + `worker/daemon.py`, and `--stop`/`--delete` CLI flags in `cli/commands_flow.py`.
  - Consolidate Streamlit UI (`ui/app.py`, `ui/council_view.py`, `ui/tabs_workers.py`) into 4 workspaces (`Office`, `Work`, `Deliberate`, `Ops & Settings`), keeping `Office -> 3D (Demo)` outside `@st.fragment`, unifying `Persona Council` + `Playbook Studio` under `Deliberate -> Sessions`, and adding `Ops & Settings -> Workers`.
  - Add `tests/unit/test_worker_lifecycle_and_ux.py`, update `docs/ROADMAP.md`, `docs/SYNC_CONTEXT.md`, and `docs/USER_GUIDE.md`.
