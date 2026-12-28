"""Unit tests for Wave 20: ui-audit (Playwright+Vision), ToolchainRegistry, and runtime_env_json."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import inspect

from agentdev.application.model_router import ModelRouter, resolve_attempt_llm_client
from agentdev.application.planner import QueuePlannerService
from agentdev.application.task_dispatch import execute_task
from agentdev.cli.main import main
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TierLevel
from agentdev.domain.personas import get_persona_preset
from agentdev.domain.runtime import resolve_runtime_settings
from agentdev.domain.visual_audit import (
    ProjectRuntimeEnv,
    VisualAuditReport,
    VisualViewportCapture,
    evaluate_deterministic_capture_gate,
    parse_visual_audit_json,
    render_visual_audit_markdown,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import (
    LlamaServerClient,
    VisionInvocationResult,
    invoke_vision_chat,
)
from agentdev.infrastructure.llm.runtime_manager import ExternalLlamaAdapter
from agentdev.infrastructure.toolchains import (
    PythonToolchainAdapter,
    ToolchainRegistry,
    UnsupportedToolchainError,
)
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter, default_playwright_capture

# Minimal 1x1 transparent PNG bytes
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_project_runtime_env_roundtrip_and_validation() -> None:
    env = ProjectRuntimeEnv(
        command_runner="docker",
        docker_image="python:3.11-slim",
        dev_server_cmd="python -m http.server 8501",
        health_url="http://127.0.0.1:8501",
        test_cmd="pytest -q",
        audit_routes=("/", "/settings"),
        viewports=((1280, 720),),
    )
    raw = env.to_json()
    restored = ProjectRuntimeEnv.from_json(raw)
    assert restored == env
    assert restored.to_dict()["audit_routes"] == ["/", "/settings"]

    fallback = ProjectRuntimeEnv.from_json("{not-json")
    assert fallback == ProjectRuntimeEnv()
    assert ProjectRuntimeEnv.from_dict(None).audit_routes == ("/",)

    with pytest.raises(ValueError, match="Unsupported command_runner"):
        ProjectRuntimeEnv(command_runner="podman")


def test_deterministic_gate_parse_json_and_markdown(tmp_path: Path) -> None:
    shot = tmp_path / "shot.png"
    shot.write_bytes(_TINY_PNG)
    clean_cap = VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)
    assert evaluate_deterministic_capture_gate([clean_cap]) == []

    bad_cap = VisualViewportCapture(
        route="/work",
        viewport=(390, 844),
        screenshot_path=shot,
        status_code=503,
        page_errors=("ReferenceError: x is not defined",),
        failed_requests=("GET /bad.css",),
    )
    findings = evaluate_deterministic_capture_gate([bad_cap])
    assert [f.severity for f in findings] == ["CRITICAL", "CRITICAL", "MINOR"]

    raw_vlm = """
    <think>inspecting layout</think>
    ```json
    {
      "defects": [
        {
          "severity": "CRITICAL",
          "title": "Overflow",
          "detail": "Button clipped",
          "route": "/work",
          "viewport": "390x844",
          "selector": "#save"
        }
      ],
      "minor": [{"title": "Tight gap", "detail": "Add 4px margin"}],
      "verified_ok": ["Sidebar contrast readable"]
    }
    ```
    """
    parsed = parse_visual_audit_json(raw_vlm)
    assert len(parsed) == 3
    assert parsed[0].severity == "CRITICAL"
    assert parsed[1].severity == "MINOR"
    assert parsed[2].severity == "OK"

    md = render_visual_audit_markdown(
        VisualAuditReport(
            target_url="http://127.0.0.1:8501",
            captures=(clean_cap,),
            defects=tuple(parsed),
            summary="Checked 1 viewport",
            passed=False,
        )
    )
    assert "# UI Visual Audit Report (FAIL)" in md
    assert "## Critical" in md
    assert "## Minor" in md
    assert "## Verified OK" in md
    assert "#save" in md


def test_toolchain_registry_default_register_and_error() -> None:
    reg = ToolchainRegistry.default()
    assert reg.list_supported() == ("python",)
    py_tc = reg.create("python")
    assert isinstance(py_tc, PythonToolchainAdapter)

    class _DummyToolchain:
        name = "ts"

        def build_repo_map(self, worktree: Path, scope: str) -> str:
            return f"{worktree}:{scope}"

        def verify_changes(self, worktree: Path, changed_paths: Any) -> dict[str, Any]:
            return {"passed": True}

    reg.register("ts", lambda **_: _DummyToolchain())
    assert reg.list_supported() == ("python", "ts")
    assert reg.create("ts").name == "ts"

    with pytest.raises(UnsupportedToolchainError, match="Unsupported toolchain 'rust'"):
        reg.create("rust")


def test_invoke_vision_chat_local_and_cloud_sanitization(tmp_path: Path) -> None:
    shot = tmp_path / "ui.png"
    shot.write_bytes(_TINY_PNG)
    captured_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "qwen-vl",
                "choices": [{"message": {"content": '{"verified_ok": ["Layout clean"]}'}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        res_local = invoke_vision_chat(
            base_url="http://127.0.0.1:8080/v1",
            model="qwen-vl",
            system_prompt="Audit UI.",
            user_prompt="Check layout",
            image_paths=[shot],
            http_client=client,
        )
        assert res_local.ok is True
        assert res_local.input_tokens == 120
        assert res_local.output_tokens == 30
        parts = captured_payloads[0]["messages"][1]["content"]
        assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")

        # Cloud URL must apply sanitize_for_cloud (wrapping + redaction/blocking)
        res_cloud = invoke_vision_chat(
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            system_prompt="Audit UI.",
            user_prompt="Check page",
            image_paths=[shot],
            api_key="test-key",
            http_client=client,
        )
        assert res_cloud.ok is True
        sent_text = captured_payloads[1]["messages"][1]["content"][0]["text"]
        assert "<repo_source>" in sent_text

        # Secret on cloud URL must be redacted before sending
        res_redacted = invoke_vision_chat(
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            system_prompt="Audit UI.",
            user_prompt="OPENAI_API_KEY=sk-1234567890abcdefghijklmnop",
            image_paths=[shot],
            http_client=client,
        )
        assert res_redacted.ok is True
        assert res_redacted.redactions_count >= 1
        redacted_text = captured_payloads[-1]["messages"][1]["content"][0]["text"]
        assert "sk-1234567890" not in redacted_text

        # Oversized / blocked payload on cloud URL must be rejected without network call
        before_count = len(captured_payloads)
        res_blocked = invoke_vision_chat(
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            system_prompt="Audit UI.",
            user_prompt="x" * 40_000,
            image_paths=[shot],
            http_client=client,
        )
        assert res_blocked.ok is False
        assert len(captured_payloads) == before_count
    finally:
        client.close()


def test_playwright_audit_adapter_offline_paths_and_missing_playwright(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Clean ImportError message when playwright is absent
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(ImportError, match=r'pip install -e "\.\[visual\]"'):
        default_playwright_capture(
            "http://127.0.0.1:8501", ("/",), ((1280, 720),), tmp_path / "arts"
        )

    worktree = tmp_path / "wt"
    worktree.mkdir()
    shot = tmp_path / "arts" / "root_1280x720.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(_TINY_PNG)
    llm = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="qwen-vl")

    adapter_missing = PlaywrightVisualAuditAdapter()
    out_missing = adapter_missing.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(health_url="http://127.0.0.1:18001"),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_missing.ok is False
    assert "playwright" in out_missing.detail.lower()

    # 2) Pass case with ephemeral dev-server teardown verification
    terminated: list[bool] = []

    class _FakeProc:
        returncode = 0

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            terminated.append(True)

        def wait(self, timeout: float = 5.0) -> int:
            return 0

        def kill(self) -> None:
            terminated.append(True)

    adapter_ok = PlaywrightVisualAuditAdapter(
        capture_fn=lambda url, routes, vps, adir: [
            VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)
        ],
        vision_fn=lambda **_: VisionInvocationResult(
            ok=True,
            text='{"verified_ok": ["All panels aligned"]}',
            model="qwen-vl",
            input_tokens=50,
            output_tokens=20,
        ),
        popen_fn=lambda *args, **kwargs: _FakeProc(),
        health_fn=lambda url: True,
    )
    out_ok = adapter_ok.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(
            dev_server_cmd="python -m http.server 8501",
            health_url="http://127.0.0.1:8501",
        ),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_ok.ok is True
    assert terminated == [True]
    report_file = worktree / "docs" / "audits" / "ui-audit.md"
    assert report_file.is_file()
    assert "All panels aligned" in report_file.read_text(encoding="utf-8")

    # 3) Critical VLM defect fails audit
    adapter_crit = PlaywrightVisualAuditAdapter(
        capture_fn=lambda url, routes, vps, adir: [
            VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)
        ],
        vision_fn=lambda **_: VisionInvocationResult(
            ok=True,
            text='{"critical": [{"title": "Broken card", "detail": "Overlaps navbar"}]}',
            model="qwen-vl",
        ),
    )
    out_crit = adapter_crit.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(health_url="http://127.0.0.1:18001"),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_crit.ok is False

    # 4) JS pageerror skips VLM completely (Tier 0 fail-fast)
    vlm_calls = 0

    def _fail_if_called(**_: Any) -> VisionInvocationResult:
        nonlocal vlm_calls
        vlm_calls += 1
        return VisionInvocationResult(ok=True, text="{}", model="x")

    adapter_js = PlaywrightVisualAuditAdapter(
        capture_fn=lambda url, routes, vps, adir: [
            VisualViewportCapture(
                route="/",
                viewport=(1280, 720),
                screenshot_path=shot,
                page_errors=("Uncaught TypeError",),
            )
        ],
        vision_fn=_fail_if_called,
    )
    out_js = adapter_js.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(health_url="http://127.0.0.1:18001"),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_js.ok is False
    assert vlm_calls == 0


def test_execute_task_ui_audit_and_model_router_requires_vision(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "dispatch.db")
    try:
        with create_session_factory(engine)() as session:
            LlmProfileRepository(session).upsert(
                LlmProfileSpec(
                    profile_id="local-text-only",
                    tier=TierLevel.LOCAL,
                    provider="llama_server",
                    model="qwen2.5-coder-7b",
                    base_url="http://127.0.0.1:8080/v1",
                    requires_vision=False,
                    vram_estimate_mb=4000,
                )
            )
            LlmProfileRepository(session).upsert(
                LlmProfileSpec(
                    profile_id="cloud-vision",
                    tier=TierLevel.CLOUD_FREE,
                    provider="openai_compat",
                    model="gpt-4o-mini",
                    base_url="https://api.openai.com/v1",
                    api_key_env="TEST_VISION_KEY",
                    requires_vision=True,
                )
            )
            proj = ProjectRepository(session).add("ui-proj", "UI Proj", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "UI audit", "ui-audit")
            goal.affinity_profile_id = "local-text-only"
            task = TaskRepository(session).create(
                goal.id, proj.id, "ui-audit", "/", target_symbol="docs/audits/ui-audit.md"
            )
            session.commit()

            # Dry-run dispatch via execute_task
            tc = ToolchainRegistry.default().create("python")
            llm = LlamaServerClient()
            out, tier, strat = execute_task(
                tc,
                tmp_path,
                task,
                llm,
                dry_run=True,
                runtime_env_json=ProjectRuntimeEnv(health_url="http://127.0.0.1:8501").to_json(),
                artifacts_dir=tmp_path / "arts",
            )
            assert out.ok is True
            assert tier == 1
            assert strat == "visual_audit"

            # ModelRouter must force requires_vision=True for ui-audit -> cloud fallback
            router = ModelRouter(
                ExternalLlamaAdapter(),
                resolve_runtime_settings(hw_preset="gpu-6gb"),
                ledger_path=tmp_path / "ledger.db",
                env={"TEST_VISION_KEY": "dummy-secret"},
            )
            client, routed_tier, warn = resolve_attempt_llm_client(
                router, session, task=task, goal=goal, project_max_tier=2
            )
            try:
                assert client is not None
                assert routed_tier == 2
                assert warn is not None and "vision" in warn.lower()
            finally:
                if hasattr(client, "close"):
                    client.close()  # type: ignore[union-attr]
    finally:
        engine.dispose()


def test_personas_planner_cli_set_env_and_alembic_0009(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for role in ("qa", "tester", "product_manager", "project_user_persona"):
        assert "ui-audit" in get_persona_preset(role).allowed_task_types

    # Planner accepts ui-audit
    class _FakeLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> Any:
            from agentdev.infrastructure.llm import LlmInvocationResult

            payload = {
                "tasks": [
                    {"task_type": "ui-audit", "target_path": "/", "recommended_tier": 2}
                ]
            }
            return LlmInvocationResult(ok=True, text=json.dumps(payload), model="fake")

    props = QueuePlannerService().propose_with_llm(tmp_path, _FakeLlm())
    assert any(p.task_type == "ui-audit" for p in props)

    # CLI project set-env + goal add --type ui-audit
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    repo.mkdir()
    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "web", "--path", str(repo), "--home", str(home)]) == 0
    capsys.readouterr()

    rc_env = main(
        [
            "project",
            "set-env",
            "web",
            "--runner",
            "docker",
            "--docker-image",
            "node:20",
            "--dev-cmd",
            "npm run dev",
            "--health-url",
            "http://127.0.0.1:3000",
            "--test-cmd",
            "npm test",
            "--routes",
            "/,/login",
            "--home",
            str(home),
        ]
    )
    assert rc_env == 0
    assert "runner=docker" in capsys.readouterr().out

    assert main(["project", "set-env", "missing", "--home", str(home)]) == 1
    assert main(
        ["goal", "add", "web", "--type", "ui-audit", "--target", "/", "--home", str(home)]
    ) == 0

    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).get_by_slug("web")
            assert proj is not None
            parsed = ProjectRuntimeEnv.from_json(proj.runtime_env_json)
            assert parsed.command_runner == "docker"
            assert parsed.audit_routes == ("/", "/login")
    finally:
        engine.dispose()

    # Alembic 0009 upgrade -> downgrade -> upgrade roundtrip
    mig_home = tmp_path / "mig0009"
    mig_home.mkdir()
    env = os.environ.copy()
    env["AGENTDEV_HOME"] = str(mig_home)
    repo_root = Path(__file__).resolve().parents[2]
    for args in (["upgrade", "head"], ["downgrade", "-1"], ["upgrade", "head"]):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {args} failed:\n{proc.stderr}\n{proc.stdout}"

    mig_engine = init_database(mig_home / "state.db")
    try:
        cols = {c["name"] for c in inspect(mig_engine).get_columns("projects")}
        assert "runtime_env_json" in cols
    finally:
        mig_engine.dispose()
