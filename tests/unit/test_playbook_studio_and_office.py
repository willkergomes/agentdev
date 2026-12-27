"""Unit tests for Playbook Studio UI, cosmic Virtual Office SVG, RUN_PLAYBOOK IPC, and A/B math."""

from __future__ import annotations

from pathlib import Path

from agentdev.application.control import ControlCommandService
from agentdev.application.playbooks import PlaybookRunner
from agentdev.domain.playbooks import get_playbook_preset
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, WorkerORM
from agentdev.infrastructure.db.models_playbooks import PlaybookRunORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.ui.office_state import build_office_snapshot, render_office_svg
from agentdev.ui.playbook_state import (
    build_playbook_status_banner,
    compare_playbook_runs,
    load_playbook_events_page,
    load_playbook_runs_page,
    load_playbook_scenarios_page,
    materialize_playbook_as_planned_goal,
    resolve_cosmic_badge,
)
from agentdev.worker import WorkerConfig, WorkerDaemon


def test_cosmic_badges_office_svg_and_ab_comparator(tmp_path: Path) -> None:
    assert resolve_cosmic_badge("architect")[0] == "ARCH"
    assert resolve_cosmic_badge("architect")[1] == "star"
    assert resolve_cosmic_badge("qa")[0] == "QA"
    assert resolve_cosmic_badge(None) == ("WRK", "moon", "#22c55e")

    repo_dir = tmp_path / "demo"
    repo_dir.mkdir()
    engine = init_database(tmp_path / "studio.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            ProjectRepository(session).add(slug="demo", name="Demo", local_path=str(repo_dir))
            session.add(
                WorkerORM(
                    worker_id="arch-vega",
                    hostname="host",
                    pid=1234,
                    status="IDLE",
                    role_id="architect",
                )
            )
            session.commit()
            assert build_playbook_status_banner(session) == ""

        runner = PlaybookRunner(factory, logs_dir=tmp_path / "logs")
        p1 = get_playbook_preset("feature-kickoff", project_slugs=("demo",))
        run_a = runner.run_playbook(p1, llm_stack_label="local-only")
        run_b = runner.run_playbook(p1, llm_stack_label="gemini-efficiency")

        with factory() as session:
            banner = build_playbook_status_banner(session)
            assert "Playbook: feature-kickoff" in banner

            snap = build_office_snapshot(session)
            assert snap.playbook_status_banner == banner
            svg = render_office_svg(snap)
            assert "<svg" in svg
            assert "ARCH" in svg
            assert "arch-vega" in svg
            assert "Playbook:" in svg

            runs, r_meta = load_playbook_runs_page(session)
            assert r_meta.total_items == 2 and len(runs) == 2
            events, e_meta = load_playbook_events_page(session, run_a.id)
            assert e_meta.total_items >= 1 and len(events) >= 1
            scenarios, s_meta = load_playbook_scenarios_page(session, run_a.id)
            assert s_meta.total_items >= 1 and len(scenarios) >= 1

            cmp = compare_playbook_runs(session, run_a.id, run_b.id)
            assert cmp.cost_delta_micro_usd == 0
            assert isinstance(cmp.cost_delta_micro_usd, int)
            assert "gemini-efficiency" in cmp.summary

            gid = materialize_playbook_as_planned_goal(session, run_a.id, "demo")
            session.commit()
            goal = session.get(GoalORM, gid)
            assert goal is not None and goal.status == "PLANNED"
    finally:
        engine.dispose()


def test_run_playbook_ipc_via_worker_daemon(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "ipc.db")
    try:
        factory = create_session_factory(engine)
        ControlCommandService(factory).enqueue(
            "RUN_PLAYBOOK",
            payload={"preset": "feature-kickoff", "mode": "simulate", "max_rounds": 1},
        )
        daemon = WorkerDaemon(
            factory,
            worktrees_root=tmp_path / "wt",
            logs_dir=tmp_path / "logs",
            config=WorkerConfig(worker_id="pm-kepler", role_id="pmo"),
        )
        daemon.run_single_tick(dry_run=True)
        with factory() as session:
            runs = list(session.query(PlaybookRunORM).all())
            assert len(runs) == 1
            assert runs[0].mode == "simulate"
            assert runs[0].status == "SUCCEEDED"
    finally:
        engine.dispose()


class _FakeCtx:
    def __init__(self, st: _FakeSt) -> None:
        self._st = st

    def __enter__(self) -> _FakeCtx:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
        return self._st.selectbox(label, options, **kwargs)

    def multiselect(self, label: str, options: list[object], **kwargs: object) -> list[object]:
        return []

    def number_input(self, label: str, value: float | int = 0, **kwargs: object) -> float | int:
        return value

    def text_input(self, label: str, value: str = "", **kwargs: object) -> str:
        return value

    def button(self, label: str, **kwargs: object) -> bool:
        return self._st.button(label, **kwargs)

    def metric(self, label: str, value: str, delta: str | None = None) -> None:
        self._st.messages.append(f"{label}={value}")

    def markdown(self, msg: str, **kwargs: object) -> None:
        self._st.messages.append(msg)

    def empty(self) -> None:
        return None


class _FakeSt:
    def __init__(self, buttons: set[str] | None = None) -> None:
        self.session_state: dict[str, object] = {}
        self.buttons = buttons or set()
        self.messages: list[str] = []
        self.dataframes: list[list[dict[str, object]]] = []

    def success(self, msg: str) -> None:
        self.messages.append(msg)

    def info(self, msg: str) -> None:
        self.messages.append(msg)

    def caption(self, msg: str) -> None:
        self.messages.append(msg)

    def markdown(self, msg: str, **kwargs: object) -> None:
        self.messages.append(msg)

    def container(self, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def expander(self, label: str, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def empty(self) -> _FakeCtx:
        return _FakeCtx(self)

    def columns(self, spec: object) -> list[_FakeCtx]:
        count = spec if isinstance(spec, int) else len(spec)  # type: ignore[arg-type]
        return [_FakeCtx(self) for _ in range(count)]

    def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
        idx = int(kwargs.get("index", 0))  # type: ignore[call-overload]
        return options[idx]

    def button(self, label: str, **kwargs: object) -> bool:
        return label in self.buttons

    def dataframe(self, rows: list[dict[str, object]], **kwargs: object) -> None:
        self.dataframes.append(rows)

    def rerun(self) -> None:
        return None


def test_render_playbook_studio_tab_smoke(tmp_path: Path) -> None:
    from agentdev.ui.playbook_view import render_playbook_studio_tab

    repo_dir = tmp_path / "demo"
    repo_dir.mkdir()
    engine = init_database(tmp_path / "ui_pb.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            ProjectRepository(session).add(slug="demo", name="Demo", local_path=str(repo_dir))
            session.commit()

        logs_dir = tmp_path / "logs"
        skills_dir = tmp_path / "skills"

        st_empty = _FakeSt()
        render_playbook_studio_tab(st_empty, factory, logs_dir, skills_dir)
        assert any("No Playbook runs recorded" in m for m in st_empty.messages)

        st_run = _FakeSt(buttons={"Run Quick Simulation (Tier 0 · simulate)"})
        render_playbook_studio_tab(st_run, factory, logs_dir, skills_dir)

        st_ipc = _FakeSt(buttons={"Queue on Worker (IPC · simulate)"})
        render_playbook_studio_tab(st_ipc, factory, logs_dir, skills_dir)

        # Second run enables A/B comparator
        st_run2 = _FakeSt(buttons={"Run Quick Simulation (Tier 0 · simulate)"})
        render_playbook_studio_tab(st_run2, factory, logs_dir, skills_dir)

        st_pop = _FakeSt(buttons={"Materialize as PLANNED Goal"})
        st_pop.session_state["playbook_studio_feedback"] = "Ready!"
        render_playbook_studio_tab(st_pop, factory, logs_dir, skills_dir)
        assert len(st_pop.dataframes) == 3
        assert any("Cost (micro_usd)=" in m for m in st_pop.messages)
    finally:
        engine.dispose()
