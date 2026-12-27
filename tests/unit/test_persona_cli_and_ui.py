"""Unit tests for `agentdev persona` CLI, cosmic worker auto-naming, and UI tab."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentdev.application.control import ControlCommandService
from agentdev.cli.main import main
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import WorkerORM
from agentdev.infrastructure.db.repositories_personas import PersonaProfileCache
from agentdev.ui.queries import load_workers
from agentdev.worker import WorkerConfig, WorkerDaemon


def test_persona_cli_lifecycle(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    PersonaProfileCache.invalidate()
    assert main(["persona", "presets"]) == 0
    presets_out = capsys.readouterr().out
    assert "architect (arch-<star>)" in presets_out
    assert "doc_specialist (doc-<moon>)" in presets_out

    uninit = tmp_path / "uninit"
    assert main(["persona", "list", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out

    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    assert main(["persona", "list", "--home", str(home)]) == 0
    assert "no persona profiles configured" in capsys.readouterr().out

    assert main(["persona", "seed", "--home", str(home)]) == 0
    assert "Seeded 11" in capsys.readouterr().out

    assert main(["persona", "show", "architect", "--home", str(home)]) == 0
    show_out = capsys.readouterr().out
    assert "arch-<star>" in show_out

    assert main(["persona", "skills", "--home", str(home)]) == 0
    assert "[builtin] python-docstrings-fim" in capsys.readouterr().out

    assert (
        main(
            [
                "persona",
                "add",
                "security_lead",
                "--prefix",
                "sec",
                "--scale",
                "black_hole",
                "--max-tier",
                "2",
                "--skill",
                "qa-gate-audit",
                "--llm",
                "local-llama",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    assert "Saved persona profile 'security_lead'" in capsys.readouterr().out

    assert main(["persona", "recommend", "--role", "doc_specialist", "--home", str(home)]) == 0
    rec_out = capsys.readouterr().out
    assert "local-llama" in rec_out

    assert main(["persona", "remove", "security_lead", "--home", str(home)]) == 0
    assert main(["persona", "remove", "security_lead", "--home", str(home)]) == 1


def test_worker_cosmic_auto_naming_and_set_role_ipc(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    assert main(["worker", "--role", "architect", "--once", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "Auto-assigned cosmic worker ID: arch-" in out

    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            workers = load_workers(session)
        assert len(workers) == 1
        assert workers[0].worker_id.startswith("arch-")
        assert workers[0].role_id == "architect"

        # Verify SET_ROLE control command updates worker config and DB row
        ControlCommandService(factory).enqueue(
            "SET_ROLE",
            payload={"role_id": "qa", "persona_slug": "strict-auditor"},
            target_worker_id=workers[0].worker_id,
        )
        daemon = WorkerDaemon(
            factory,
            worktrees_root=home / "worktrees",
            config=WorkerConfig(worker_id=workers[0].worker_id, role_id="architect"),
        )
        daemon.run_single_tick(dry_run=True)
        with factory() as session:
            w = session.get(WorkerORM, workers[0].worker_id)
            assert w is not None
            assert w.role_id == "qa"
            assert w.persona_slug == "strict-auditor"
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
        return list(kwargs.get("default", []))  # type: ignore[arg-type]

    def checkbox(self, label: str, value: bool = False, **kwargs: object) -> bool:
        return value

    def text_input(self, label: str, **kwargs: object) -> str:
        return ""

    def button(self, label: str, **kwargs: object) -> bool:
        return self._st.button(label, **kwargs)

    def form_submit_button(self, label: str, **kwargs: object) -> bool:
        return False

    def markdown(self, msg: str, **kwargs: object) -> None:
        self._st.markdown(msg, **kwargs)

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

    def error(self, msg: str) -> None:
        self.messages.append(msg)

    def caption(self, msg: str) -> None:
        self.messages.append(msg)

    def markdown(self, msg: str, **kwargs: object) -> None:
        self.messages.append(msg)

    def container(self, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def expander(self, label: str, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def form(self, key: str, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def empty(self) -> _FakeCtx:
        return _FakeCtx(self)

    def columns(self, spec: object) -> list[_FakeCtx]:
        count = spec if isinstance(spec, int) else len(spec)  # type: ignore[arg-type]
        return [_FakeCtx(self) for _ in range(count)]

    def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
        idx = int(kwargs.get("index", 0))  # type: ignore[call-overload]
        return options[idx]

    def checkbox(self, label: str, value: bool = False, **kwargs: object) -> bool:
        return value

    def text_input(self, label: str, **kwargs: object) -> str:
        return ""

    def multiselect(self, label: str, options: list[object], **kwargs: object) -> list[object]:
        return list(kwargs.get("default", []))  # type: ignore[arg-type]

    def button(self, label: str, **kwargs: object) -> bool:
        return label in self.buttons

    def form_submit_button(self, label: str, **kwargs: object) -> bool:
        return False

    def dataframe(self, rows: list[dict[str, object]], **kwargs: object) -> None:
        self.dataframes.append(rows)

    def rerun(self) -> None:
        return None


def test_render_personas_tab_smoke(tmp_path: Path) -> None:
    from agentdev.ui.tabs_personas import render_personas_tab

    PersonaProfileCache.invalidate()
    engine = init_database(tmp_path / "ui.db")
    try:
        factory = create_session_factory(engine)
        skills_dir = tmp_path / "skills"

        st_empty = _FakeSt()
        render_personas_tab(st_empty, factory, skills_dir)
        assert any("No persona profiles configured" in m for m in st_empty.messages)

        st_seed = _FakeSt(buttons={"Seed Role Presets", "Recommend"})
        render_personas_tab(st_seed, factory, skills_dir)

        st_pop = _FakeSt()
        st_pop.session_state["personas_feedback"] = "Seeded!"
        render_personas_tab(st_pop, factory, skills_dir)
        assert len(st_pop.dataframes) == 2
        assert any(r["role_id"] == "architect" for r in st_pop.dataframes[0])
        assert any(r["origin"] == "[builtin]" for r in st_pop.dataframes[1])
    finally:
        engine.dispose()
