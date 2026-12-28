"""Unit tests for `agentdev llm` CLI subcommands."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentdev.cli.main import main
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache


def test_llm_cli_presets_and_uninitialized_db(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["llm", "presets"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "gemini-efficiency" in out
    assert "hybrid-gemini-openrouter" in out
    assert "openai-compat-stack" in out
    assert "gemini-3.5-flash-lite" in out
    assert "gemini-3.8-flash" in out

    uninit = tmp_path / "uninit"
    assert main(["llm", "list", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out
    assert main(["llm", "apply-preset", "gemini-efficiency", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out
    assert main(["llm", "check", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out
    assert main(["llm", "remove", "x", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out


def test_llm_cli_apply_list_add_check_remove(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    LlmProfileCache.invalidate()
    home = tmp_path / "agentdev-home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    # Empty list & check
    assert main(["llm", "list", "--home", str(home)]) == 0
    assert "no LLM profiles configured" in capsys.readouterr().out
    assert main(["llm", "check", "--home", str(home)]) == 0
    assert "no enabled LLM profiles" in capsys.readouterr().out

    # Unknown preset
    assert main(["llm", "apply-preset", "nonexistent-preset", "--home", str(home)]) == 1
    assert "Unknown LLM preset" in capsys.readouterr().out

    # Apply default Gemini preset
    assert main(["llm", "apply-preset", "gemini-efficiency", "--home", str(home)]) == 0
    assert "Applied preset 'gemini-efficiency'" in capsys.readouterr().out

    # List all and filtered by tier
    assert main(["llm", "list", "--home", str(home)]) == 0
    list_out = capsys.readouterr().out
    assert "local-llama" in list_out
    assert "gemini-t2-lite" in list_out
    assert "gemini-t2-flash" in list_out
    assert "gemini-t3-pro" in list_out

    assert main(["llm", "list", "--tier", "2", "--home", str(home)]) == 0
    t2_out = capsys.readouterr().out
    assert "gemini-t2-lite" in t2_out
    assert "local-llama" not in t2_out

    # Check key status without leaking secret values
    secret_value = "SUPER_SECRET_KEY_VALUE_12345"
    monkeypatch.setenv("GEMINI_API_KEY", secret_value)
    monkeypatch.delenv("CUSTOM_TEST_KEY", raising=False)

    assert (
        main(
            [
                "llm",
                "add",
                "custom-t2",
                "--tier",
                "2",
                "--provider",
                "openai_compat",
                "--model",
                "gemini-4-helium",
                "--base-url",
                "https://example.invalid/v1",
                "--api-key-env",
                "CUSTOM_TEST_KEY",
                "--ctx",
                "32768",
                "--rpm",
                "10",
                "--rpd",
                "100",
                "--priority",
                "50",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    assert "Saved LLM profile 'custom-t2'" in capsys.readouterr().out

    assert main(["llm", "check", "--home", str(home)]) == 0
    chk_out = capsys.readouterr().out
    assert "local-llama" in chk_out and "NO_KEY_NEEDED" in chk_out
    assert "gemini-t2-lite" in chk_out and "SET" in chk_out
    assert "custom-t2" in chk_out and "MISSING_KEY" in chk_out
    assert secret_value not in chk_out

    # Validation error on add
    assert (
        main(
            [
                "llm",
                "add",
                "bad",
                "--tier",
                "2",
                "--provider",
                "gemini",
                "--model",
                "gemini-3.8-flash",
                "--ctx",
                "64",
                "--home",
                str(home),
            ]
        )
        == 1
    )
    assert "context_window" in capsys.readouterr().out

    # Keep-existing upsert
    assert (
        main(
            [
                "llm",
                "apply-preset",
                "gemini-efficiency",
                "--keep-existing",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["llm", "list", "--home", str(home)]) == 0
    assert "custom-t2" in capsys.readouterr().out

    # Remove existing and missing
    assert main(["llm", "remove", "custom-t2", "--home", str(home)]) == 0
    assert "Removed LLM profile 'custom-t2'" in capsys.readouterr().out
    assert main(["llm", "remove", "custom-t2", "--home", str(home)]) == 1
    assert "unknown LLM profile" in capsys.readouterr().out


class _FakeCtx:
    def __init__(self, st: _FakeSt) -> None:
        self._st = st

    def __enter__(self) -> _FakeCtx:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
        return self._st.selectbox(label, options, **kwargs)

    def checkbox(self, label: str, value: bool = False, **kwargs: object) -> bool:
        return self._st.checkbox(label, value=value, **kwargs)

    def button(self, label: str, **kwargs: object) -> bool:
        return self._st.button(label, **kwargs)

    def text_input(self, label: str, **kwargs: object) -> str:
        return self._st.text_input(label, **kwargs)

    def number_input(self, label: str, value: int = 0, **kwargs: object) -> int:
        return value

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

    def pop(self, key: str, default: object = None) -> object:
        return self.session_state.pop(key, default)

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

    def button(self, label: str, **kwargs: object) -> bool:
        return label in self.buttons

    def form_submit_button(self, label: str, **kwargs: object) -> bool:
        return False

    def dataframe(self, rows: list[dict[str, object]], **kwargs: object) -> None:
        self.dataframes.append(rows)

    def rerun(self) -> None:
        return None


def test_render_llm_profiles_tab_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentdev.infrastructure.db import create_session_factory, init_database
    from agentdev.ui.tabs_llm import _key_status, render_llm_profiles_tab

    LlmProfileCache.invalidate()
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-never-shown")
    engine = init_database(tmp_path / "ui.db")
    try:
        factory = create_session_factory(engine)
        # Empty state
        st_empty = _FakeSt()
        render_llm_profiles_tab(st_empty, factory)
        assert any("No LLM profiles configured" in m for m in st_empty.messages)

        # Apply preset via button
        st_apply = _FakeSt(buttons={"Apply Preset"})
        render_llm_profiles_tab(st_apply, factory)

        # Populated table state (must not leak raw secret value)
        st_pop = _FakeSt()
        st_pop.session_state["llm_profiles_feedback"] = "Applied!"
        render_llm_profiles_tab(st_pop, factory)
        assert len(st_pop.dataframes) == 2
        rows = st_pop.dataframes[0]
        assert any(
            r["profile_id"] == "local-llama" and r["key_status"] == "NO_KEY_NEEDED" for r in rows
        )
        assert any(r["profile_id"] == "gemini-t2-lite" and r["key_status"] == "SET" for r in rows)
        assert "dummy-key-never-shown" not in str(rows)

        # Direct helper check
        with factory() as session:
            profiles = list(LlmProfileCache.get_profiles(session))
        assert _key_status(profiles[0]) in ("NO_KEY_NEEDED", "SET", "MISSING_KEY")
    finally:
        engine.dispose()


def test_render_llm_profiles_tab_form_local_runtime_fields(tmp_path: Path) -> None:
    from agentdev.infrastructure.db import create_session_factory, init_database
    from agentdev.ui.tabs_llm import render_llm_profiles_tab

    class _FormCtx(_FakeCtx):
        def text_input(self, label: str, **kwargs: object) -> str:
            return self._st.text_input(label, **kwargs)

        def number_input(self, label: str, value: int = 0, **kwargs: object) -> int:
            return self._st._nums.get(label, value)  # type: ignore[attr-defined,no-any-return]

        def form_submit_button(self, label: str, **kwargs: object) -> bool:
            return label == "Save Profile"

    class _FormSt(_FakeSt):
        def __init__(self) -> None:
            super().__init__()
            self._texts = {
                "Profile ID": "vlm-local-custom",
                "Model ID (free text)": "qwen2.5-vl-3b",
                "API Key Env Var Name": "",
                "Base URL (optional override)": "http://127.0.0.1:8080/v1",
                "Local GGUF Model Path (optional)": "models/qwen-vl.gguf",
                "Vision mmproj Path (optional)": "models/mmproj.gguf",
                "Draft Model Path (optional)": "models/draft.gguf",
            }
            self._nums: dict[str, int | float] = {
                "Context Window": 8192,
                "RPM Limit (0=none)": 0,
                "RPD Limit (0=none)": 0,
                "Priority": 10,
                "VRAM Estimate (MB)": 4300,
                "Default Temperature": 0.2,
            }

        def expander(self, label: str, **kwargs: object) -> _FakeCtx:
            return _FormCtx(self)

        def form(self, key: str, **kwargs: object) -> _FakeCtx:
            return _FormCtx(self)

        def columns(self, spec: object) -> list[_FakeCtx]:
            count = spec if isinstance(spec, int) else len(spec)  # type: ignore[arg-type]
            return [_FormCtx(self) for _ in range(count)]

        def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
            if label == "Tier":
                return 1
            if label == "Provider":
                return "llama_server"
            return super().selectbox(label, options, **kwargs)

        def text_input(self, label: str, **kwargs: object) -> str:
            return self._texts.get(label, "")

        def checkbox(self, label: str, value: bool = False, **kwargs: object) -> bool:
            if label == "Requires Vision (VLM)":
                return True
            return value

        def form_submit_button(self, label: str, **kwargs: object) -> bool:
            return label == "Save Profile"

    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "ui_form.db")
    try:
        factory = create_session_factory(engine)
        st = _FormSt()
        render_llm_profiles_tab(st, factory)
        with factory() as session:
            saved = [
                p
                for p in LlmProfileCache.get_profiles(session)
                if p.profile_id == "vlm-local-custom"
            ]
        assert len(saved) == 1
        prof = saved[0]
        assert prof.vram_estimate_mb == 4300
        assert prof.requires_vision is True
        assert prof.default_temperature == 0.2
        assert prof.local_runtime is not None
        assert prof.local_runtime.model_path == "models/qwen-vl.gguf"
        assert prof.local_runtime.mmproj_path == "models/mmproj.gguf"
        assert prof.local_runtime.draft_model_path == "models/draft.gguf"
    finally:
        engine.dispose()

