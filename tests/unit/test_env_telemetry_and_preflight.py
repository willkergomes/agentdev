"""Unit tests for Wave 26.2: .env auto-load, UI DB/telemetry caching, doctor & preflight."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from agentdev.cli.main import main
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TierLevel
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.config import load_dotenv_if_present
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import (
    LlamaServerClient,
    ServerLiveTelemetry,
    VisionInvocationResult,
)
from agentdev.infrastructure.llm.doctor import (
    inspect_llama_runtime_files,
    probe_llama_health,
)
from agentdev.infrastructure.visual.playwright_audit import (
    PlaywrightVisualAuditAdapter,
    check_visual_audit_readiness,
)
from agentdev.ui import app as ui_app
from agentdev.ui import telemetry as ui_telemetry


def test_load_dotenv_if_present_parsing_precedence_and_skips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cwd_dir = tmp_path / "cwd"
    home_dir = tmp_path / "home"
    cwd_dir.mkdir()
    home_dir.mkdir()

    secret_cwd = "SECRET_CWD_VALUE_999"
    secret_home = "SECRET_HOME_VALUE_888"
    (cwd_dir / ".env").write_bytes(
        b"\xef\xbb\xbf"
        b"# comment line\n"
        b"\n"
        b'export GEMINI_API_KEY = "' + secret_cwd.encode("utf-8") + b'"\n'
        b"SINGLE_QUOTED='val=with=equals'\n"
        b"INVALID_LINE_WITHOUT_EQUALS\n"
        b"EXISTING_VAR=from_dotenv\n"
    )
    (home_dir / ".env").write_text(
        f"GEMINI_API_KEY={secret_home}\nHOME_ONLY=from_home\n",
        encoding="utf-8",
    )

    # Auto-skip under pytest when search_dirs and env are both None
    assert "PYTEST_CURRENT_TEST" in os.environ
    assert load_dotenv_if_present() == []

    # Respect AGENTDEV_NO_DOTENV=true
    skipped_env: dict[str, str] = {"AGENTDEV_NO_DOTENV": "true"}
    assert load_dotenv_if_present([cwd_dir], env=skipped_env) == []
    assert "GEMINI_API_KEY" not in skipped_env

    # Default search dirs deduplication & no-override precedence
    target_env: dict[str, str] = {
        "AGENTDEV_HOME": str(home_dir),
        "EXISTING_VAR": "already_set",
    }
    monkeypatch.chdir(cwd_dir)
    loaded = load_dotenv_if_present(env=target_env)
    assert loaded == [(cwd_dir / ".env").resolve(), (home_dir / ".env").resolve()]
    assert target_env["GEMINI_API_KEY"] == secret_cwd
    assert target_env["SINGLE_QUOTED"] == "val=with=equals"
    assert target_env["EXISTING_VAR"] == "already_set"
    assert target_env["HOME_ONLY"] == "from_home"

    # override=True replaces existing keys
    loaded_override = load_dotenv_if_present([cwd_dir, cwd_dir], override=True, env=target_env)
    assert len(loaded_override) == 1
    assert target_env["EXISTING_VAR"] == "from_dotenv"

    captured = capsys.readouterr()
    assert secret_cwd not in captured.out + captured.err
    assert secret_home not in captured.out + captured.err


def test_ui_session_factory_cache_and_render_app_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ui_app._SESSION_FACTORY_CACHE.clear()
    db_path = tmp_path / "ui_cache.db"
    init_calls: list[Path] = []
    real_init = init_database

    def _counting_init(path: Path) -> Any:
        init_calls.append(path)
        return real_init(path)

    monkeypatch.setattr(ui_app, "init_database", _counting_init)
    f1 = ui_app._cached_session_factory(None, str(db_path))
    f2 = ui_app._cached_session_factory(None, str(db_path))
    assert f1 is f2
    assert len(init_calls) == 1

    dotenv_calls: list[bool] = []
    monkeypatch.setattr(
        ui_app,
        "load_dotenv_if_present",
        lambda: dotenv_calls.append(True) or [],
    )
    fake_st = MagicMock()
    monkeypatch.setitem(__import__("sys").modules, "streamlit", fake_st)
    monkeypatch.setenv("AGENTDEV_HOME", str(tmp_path / "missing_home"))
    ui_app.render_app()
    assert dotenv_calls == [True]
    ui_app._SESSION_FACTORY_CACHE.clear()


def test_telemetry_ttl_cache_bypass_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ui_telemetry.DEFAULT_TELEMETRY_CACHE_TTL_SECONDS == 10.0
    ui_telemetry.clear_telemetry_cache()
    engine = init_database(tmp_path / "tel.db")
    calls: list[float] = []
    now = [100.0]

    def _fake_get_live(self: LlamaServerClient, *, timeout_seconds: float = 2.0) -> Any:
        calls.append(timeout_seconds)
        return ServerLiveTelemetry(
            online=True,
            model=f"model-{len(calls)}",
            n_ctx=8192,
            total_slots=1,
            busy_slots=0,
            kv_cached_tokens=42,
            tokens_per_sec=19.5,
        )

    monkeypatch.setattr(LlamaServerClient, "get_live_telemetry", _fake_get_live)
    monkeypatch.setattr(ui_telemetry.time, "monotonic", lambda: now[0])

    try:
        with create_session_factory(engine)() as session:
            # 1st call populates cache with timeout_seconds=0.35
            t1 = ui_telemetry.load_sidebar_llm_telemetry(session, base_url="http://127.0.0.1:8080/v1")
            assert t1.model == "model-1"
            assert calls == [0.35]

            # 2nd call within TTL uses cache
            now[0] = 105.0
            t2 = ui_telemetry.load_sidebar_llm_telemetry(session, base_url="http://127.0.0.1:8080/v1")
            assert t2.model == "model-1"
            assert len(calls) == 1

            # bypass_cache=True forces fresh fetch
            t3 = ui_telemetry.load_sidebar_llm_telemetry(
                session, base_url="http://127.0.0.1:8080/v1", bypass_cache=True
            )
            assert t3.model == "model-2"
            assert calls == [0.35, 0.35]

            # TTL expiry forces fresh fetch
            now[0] = 120.0
            t4 = ui_telemetry.load_sidebar_llm_telemetry(session, base_url="http://127.0.0.1:8080/v1")
            assert t4.model == "model-3"

            # clear_telemetry_cache() invalidates immediately
            ui_telemetry.clear_telemetry_cache()
            t5 = ui_telemetry.load_sidebar_llm_telemetry(session, base_url="http://127.0.0.1:8080/v1")
            assert t5.model == "model-4"

            # Explicit llm_client always bypasses cache
            mock_client = MagicMock(spec=LlamaServerClient)
            mock_client.model = "explicit"
            mock_client.get_live_telemetry.return_value = ServerLiveTelemetry(
                online=True, model="explicit-live", n_ctx=4096
            )
            t6 = ui_telemetry.load_sidebar_llm_telemetry(session, llm_client=mock_client)
            assert t6.model == "explicit-live"
            mock_client.get_live_telemetry.assert_called_once_with(timeout_seconds=0.35)
    finally:
        ui_telemetry.clear_telemetry_cache()
        engine.dispose()


def test_visual_audit_readiness_and_venv_boot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agentdev.infrastructure.visual.playwright_audit.importlib.util.find_spec",
        lambda name: object() if name == "playwright" else None,
    )
    ok = check_visual_audit_readiness(
        ProjectRuntimeEnv(
            health_url="http://127.0.0.1:8501",
            dev_server_cmd="python -m http.server",
        ),
        has_vision_profile=True,
    )
    assert ok.ready is True
    assert dict((n, flag) for n, flag, _ in ok.checks)["playwright"] is True

    bad_url = check_visual_audit_readiness(ProjectRuntimeEnv(), has_vision_profile=False)
    assert bad_url.ready is False
    assert "health_url" in bad_url.summary
    assert "vision_profile" in bad_url.summary

    monkeypatch.setattr(
        "agentdev.infrastructure.visual.playwright_audit.importlib.util.find_spec",
        lambda _name: None,
    )
    bad_pw = check_visual_audit_readiness(
        ProjectRuntimeEnv(health_url="http://127.0.0.1:8501"), has_vision_profile=True
    )
    assert bad_pw.ready is False
    assert "playwright" in bad_pw.summary

    # _boot_dev_server resolves leading python / python.exe to worktree .venv
    wt = tmp_path / "wt"
    win_py = wt / ".venv" / "Scripts" / "python.exe"
    win_py.parent.mkdir(parents=True)
    win_py.write_bytes(b"")
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")

    spawned_cmds: list[list[str]] = []

    class _Proc:
        returncode = 0

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float = 5.0) -> int:
            return 0

        def kill(self) -> None:
            return None

    def _fake_popen(cmd: list[str], **_kw: Any) -> _Proc:
        spawned_cmds.append(list(cmd))
        return _Proc()

    adapter = PlaywrightVisualAuditAdapter(
        capture_fn=lambda url, routes, vps, adir: [
            VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)
        ],
        vision_fn=lambda **_: VisionInvocationResult(
            ok=True, text='{"verified_ok": ["clean"]}', model="vlm"
        ),
        popen_fn=_fake_popen,
        health_fn=lambda _u: True,
    )
    out = adapter.run_audit(
        wt,
        runtime_env=ProjectRuntimeEnv(
            dev_server_cmd="python.exe -m streamlit run app.py",
            health_url="http://127.0.0.1:8501",
        ),
        artifacts_dir=tmp_path / "arts",
        llm=LlamaServerClient(),
    )
    assert out.ok is True
    assert spawned_cmds[0][0] == str(win_py.resolve())


def test_probe_llama_health_runtime_status_and_doctor_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _ready_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if req.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "default_generation_settings": {
                        "n_ctx": 16384,
                        "model": "qwen3.5-4b.gguf",
                    },
                    "total_slots": 2,
                },
            )
        if req.url.path == "/slots":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 0,
                        "is_processing": True,
                        "n_ctx": 16384,
                        "timings": {"predicted_per_second": 24.5},
                    }
                ],
            )
        return httpx.Response(404)

    ready_probe = probe_llama_health(
        http_client=httpx.Client(transport=httpx.MockTransport(_ready_handler))
    )
    assert ready_probe.status == "READY"
    assert ready_probe.model == "qwen3.5-4b.gguf"
    assert ready_probe.n_ctx == 16384
    assert ready_probe.busy_slots == 1
    assert ready_probe.total_slots == 2
    assert ready_probe.tps == 24.5

    loading_probe = probe_llama_health(
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(503, json={"error": "loading"}))
        )
    )
    assert loading_probe.status == "LOADING"

    def _err_handler(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    offline_probe = probe_llama_health(
        http_client=httpx.Client(transport=httpx.MockTransport(_err_handler))
    )
    assert offline_probe.status == "OFFLINE"

    rt_dir = tmp_path / "home" / "runtime"
    rt_dir.mkdir(parents=True)
    (rt_dir / "llama.pid").write_text("4321\n", encoding="utf-8")
    (rt_dir / "llama-stderr.log").write_text("line1\nready on 8080\n\n", encoding="utf-8")
    files = inspect_llama_runtime_files(rt_dir, pid_alive_fn=lambda _h, pid: pid == 4321)
    assert files.pid == 4321
    assert files.pid_alive is True
    assert files.stderr_last_line == "ready on 8080"

    # CLI runtime status prints live probe, pid, and stderr last line
    monkeypatch.setattr("agentdev.cli.commands_llm.probe_llama_health", lambda **_kw: ready_probe)
    monkeypatch.setattr("agentdev.cli.commands_llm.is_local_pid_alive", lambda _h, pid: pid == 4321)
    assert main(["llm", "runtime", "status", "--home", str(tmp_path / "home")]) == 0
    rt_out = capsys.readouterr().out
    assert "live_health=READY" in rt_out
    assert "slots=1/2" in rt_out
    assert "tps=24.5" in rt_out
    assert "pid=4321 (ALIVE)" in rt_out
    assert "stderr_last=ready on 8080" in rt_out

    # CLI doctor with initialized DB, project, .env, CF gateway & secret redaction
    LlmProfileCache.invalidate()
    home = tmp_path / "doc-home"
    proj_repo = tmp_path / "repo"
    proj_repo.mkdir()
    (home).mkdir(parents=True)
    secret_val = "DO_NOT_LEAK_DOCTOR_SECRET"
    (home / ".env").write_text(f"GEMINI_API_KEY={secret_val}\n", encoding="utf-8")
    monkeypatch.chdir(proj_repo)
    monkeypatch.setenv("GEMINI_API_KEY", secret_val)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("CF_AI_GATEWAY_ACCOUNT_ID", "acc-1")
    monkeypatch.setenv("CF_AI_GATEWAY_NAME", "gw-1")
    monkeypatch.setenv("CF_AI_GATEWAY_TOKEN", "CF_SECRET_TOKEN_XYZ")
    monkeypatch.delenv("AGENTDEV_CF_AI_GATEWAY_PROXY", raising=False)

    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "demo", "--path", str(proj_repo), "--home", str(home)]) == 0
    assert (
        main(
            [
                "project",
                "set-env",
                "demo",
                "--health-url",
                "http://127.0.0.1:8501",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            repo.upsert(
                LlmProfileSpec(
                    profile_id="local-vlm",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen-vl",
                    requires_vision=True,
                )
            )
            repo.upsert(
                LlmProfileSpec(
                    profile_id="gem-t2",
                    tier=TierLevel.CLOUD_FREE,
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    api_key_env="GEMINI_API_KEY",
                )
            )
            repo.upsert(
                LlmProfileSpec(
                    profile_id="or-t2",
                    tier=TierLevel.CLOUD_FREE,
                    provider="openai_compat",
                    model="qwen-free",
                    base_url="https://openrouter.ai/api/v1",
                    api_key_env="OPENROUTER_API_KEY",
                )
            )
            # Also validate ProjectRepository exists for coverage
            assert ProjectRepository(session).get_by_slug("demo") is not None
            session.commit()
    finally:
        engine.dispose()

    monkeypatch.setattr(
        "agentdev.infrastructure.llm.doctor.probe_llama_health",
        lambda *a, **k: ready_probe,
    )
    monkeypatch.setattr(
        "agentdev.infrastructure.visual.playwright_audit.importlib.util.find_spec",
        lambda name: object() if name == "playwright" else None,
    )
    capsys.readouterr()
    assert main(["llm", "doctor", "--project", "demo", "--home", str(home)]) == 0
    doc_out = capsys.readouterr().out
    assert "1) .env files:" in doc_out
    assert "2) llama-server" in doc_out and "READY" in doc_out
    assert (
        "3) Cloudflare AI Gateway: ACTIVE (acc-1/gw-1 | Auth: SET "
        "| mode=DIRECT_FIRST (compat-ready))" in doc_out
    )
    assert "SET=1 | MISSING_KEY=1 | NO_KEY_NEEDED=1" in doc_out
    assert "5) ui-audit readiness [project=demo]: READY" in doc_out
    assert secret_val not in doc_out
    assert "CF_SECRET_TOKEN_XYZ" not in doc_out

    monkeypatch.setenv("AGENTDEV_CF_AI_GATEWAY_PROXY", "1")
    assert main(["llm", "doctor", "--project", "demo", "--home", str(home)]) == 0
    proxy_doc_out = capsys.readouterr().out
    assert "3) Cloudflare AI Gateway: ACTIVE (acc-1/gw-1 | Auth: SET | mode=PROXY)" in proxy_doc_out

    assert main(["llm", "doctor", "--project", "missing-proj", "--home", str(home)]) == 1
    assert "unknown project slug" in capsys.readouterr().out
