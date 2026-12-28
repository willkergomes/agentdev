"""Unit tests for Wave 27: devops persona, fail-closed ui-audit, and env-discover."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentdev.application.env_discovery import discover_project_runtime_env
from agentdev.application.task_dispatch import execute_task
from agentdev.domain.cosmic_names import CosmicScale, generate_cosmic_worker_id
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset, is_action_allowed
from agentdev.domain.runtime_env import (
    AuditManifest,
    detect_env_example_keys,
    extract_fastapi_routes_from_source,
    verify_server_fingerprint,
)
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.llm import LlamaServerClient, VisionInvocationResult
from agentdev.infrastructure.toolchains import ToolchainRegistry
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_devops_persona_preset_and_least_privilege() -> None:
    ops = get_persona_preset("devops")
    assert ops.short_prefix == "ops"
    assert ops.cosmic_scale == CosmicScale.PLANET
    assert ops.max_tier == 2
    assert ops.council_seat == "MAINTAINER"
    assert "env-discover" in ops.allowed_task_types
    assert "env-up" in ops.allowed_task_types
    assert "env-down" in ops.allowed_task_types
    assert is_action_allowed(ops, "manage_runtime_env") is True
    assert is_action_allowed(ops, "read_repo") is True
    assert is_action_allowed(ops, "edit_worktree") is False
    assert is_action_allowed(ops, "commit_worktree") is False
    assert generate_cosmic_worker_id("devops").startswith("ops-")


def test_runtime_env_pure_helpers_and_backward_compatibility() -> None:
    # Backward compatibility for legacy ProjectRuntimeEnv JSON
    legacy = ProjectRuntimeEnv.from_json(json.dumps({"health_url": "http://127.0.0.1:18000"}))
    assert legacy.expected_fingerprint == ""
    assert legacy.audit_manifest_path == ""

    full = ProjectRuntimeEnv(
        health_url="http://127.0.0.1:18000",
        expected_fingerprint="SAMPLE_APP",
        audit_manifest_path=".agents/audit_manifest.json",
    )
    assert ProjectRuntimeEnv.from_json(full.to_json()) == full

    src = """
from fastapi import APIRouter, FastAPI
app = FastAPI()
router = APIRouter()

@app.get("/health")
def health():
    return {"ok": True}

@router.post('/api/v1/login')
async def login():
    pass

@router.get("/health")
def duplicate_ignored():
    pass
"""
    routes = extract_fastapi_routes_from_source(src)
    assert routes == [("GET", "/health"), ("POST", "/api/v1/login")]

    env_text = """
# Database settings
export DATABASE_URL=sqlite:///./app.db
APP_SECRET_KEY=changeme
SAMPLE_ADMIN_PIN=1234
APP_SECRET_KEY=duplicate
BAD-KEY=ignored
"""
    assert detect_env_example_keys(env_text) == [
        "DATABASE_URL",
        "APP_SECRET_KEY",
        "SAMPLE_ADMIN_PIN",
    ]

    assert verify_server_fingerprint("any", {}, "") is True
    assert verify_server_fingerprint("<html>Sample Web</html>", {}, "sample") is True
    assert verify_server_fingerprint("<html>ok</html>", {"X-App": "Sample-API"}, "sample") is True
    assert (
        verify_server_fingerprint(
            "<title>agentdev Control Plane</title>",
            {"Server": "Tornado"},
            "SAMPLE_APP",
        )
        is False
    )

    manifest = AuditManifest.from_dict({
        "app_name": "sample-web",
        "expected_fingerprint": "SAMPLE_APP",
        "actors": [{"kind": "pin_entry", "url": "/login", "pin_env": "SAMPLE_PIN"}],
        "scenarios": [{"name": "home", "route": "/", "actor": "public"}],
    })
    assert manifest.app_name == "sample-web"
    assert len(manifest.actors) == 1
    assert manifest.actors[0].pin_env == "SAMPLE_PIN"
    assert manifest.scenarios[0].route == "/"


def test_ui_audit_fail_closed_and_fingerprint_guard(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    shot = tmp_path / "arts" / "shot.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(_TINY_PNG)
    llm = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="qwen-vl")

    capture_calls = 0

    def _capture(_url: str, _routes: Any, _vps: Any, _adir: Path) -> list[VisualViewportCapture]:
        nonlocal capture_calls
        capture_calls += 1
        return [VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)]

    adapter_mismatch = PlaywrightVisualAuditAdapter(
        capture_fn=_capture,
        vision_fn=lambda **_: VisionInvocationResult(
            ok=True, text='{"verified_ok": ["OK"]}', model="qwen-vl"
        ),
        fingerprint_fn=lambda _url: (
            "<html><title>agentdev Control Plane</title></html>",
            {"Content-Type": "text/html"},
        ),
    )

    # 1) Empty health_url fails closed (both normal and dry_run), never touching port 8501
    out_empty = adapter_mismatch.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_empty.ok is False
    assert "missing health_url" in out_empty.detail
    assert "8501" in out_empty.detail

    out_empty_dry = adapter_mismatch.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
        dry_run=True,
    )
    assert out_empty_dry.ok is False
    assert capture_calls == 0

    # 2) Wrong app fingerprint blocks BEFORE taking any screenshot
    out_mismatch = adapter_mismatch.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(
            health_url="http://127.0.0.1:18000",
            expected_fingerprint="SAMPLE_APP",
        ),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_mismatch.ok is False
    assert "fingerprint mismatch" in out_mismatch.detail.lower()
    assert capture_calls == 0

    # 3) Matching fingerprint proceeds to Playwright capture + VLM
    adapter_match = PlaywrightVisualAuditAdapter(
        capture_fn=_capture,
        vision_fn=lambda **_: VisionInvocationResult(
            ok=True, text='{"verified_ok": ["Sample dashboard clean"]}', model="qwen-vl"
        ),
        fingerprint_fn=lambda _url: ("<html><h1>SAMPLE_APP Portal</h1></html>", {}),
    )
    out_match = adapter_match.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(
            health_url="http://127.0.0.1:18000",
            expected_fingerprint="SAMPLE_APP",
        ),
        artifacts_dir=tmp_path / "arts",
        llm=llm,
    )
    assert out_match.ok is True
    assert capture_calls == 1


def test_discover_project_runtime_env_and_dispatch(tmp_path: Path) -> None:
    repo = tmp_path / "sample-web"
    (repo / "src" / "sample" / "routes").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "docs").mkdir()
    (repo / ".agents").mkdir()

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "sample-web"\ndependencies = ["fastapi>=0.115", "uvicorn"]\n',
        encoding="utf-8",
    )
    (repo / "alembic.ini").write_text("[alembic]\nscript_location = migrations\n", encoding="utf-8")
    (repo / "scripts" / "seed_demo.py").write_text("print('seed')\n", encoding="utf-8")
    (repo / "src" / "sample" / "main.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/health")\ndef h(): return {}\n',
        encoding="utf-8",
    )
    (repo / "src" / "sample" / "routes" / "orders.py").write_text(
        'from fastapi import APIRouter\nrouter = APIRouter()\n'
        '@router.get("/orders")\ndef list_orders(): return []\n'
        '@router.post("/orders")\ndef create_order(): return {}\n',
        encoding="utf-8",
    )
    (repo / ".env.example").write_text(
        "DATABASE_URL=sqlite:///./dev.db\nJWT_SECRET=placeholder\n",
        encoding="utf-8",
    )
    # Real .env MUST NEVER be read or leaked
    (repo / ".env").write_text(
        "TOP_SECRET_NEVER_READ=supersecret_token_999\nJWT_SECRET=real_prod_secret\n",
        encoding="utf-8",
    )
    (repo / "docs" / "OPERATIONAL_PLAYBOOK.md").write_text("# Playbook\n", encoding="utf-8")
    # UTF-8 BOM audit manifest
    (repo / ".agents" / "audit_manifest.json").write_bytes(
        (
            "\ufeff"
            + json.dumps({
                "app_name": "sample-web",
                "expected_fingerprint": "Sample",
                "actors": [{"kind": "form_login", "url": "/login", "username_env": "DEMO_USER"}],
                "scenarios": [{"name": "Orders", "route": "/orders", "actor": "staff"}],
            })
        ).encode("utf-8")
    )

    outcome, plan = discover_project_runtime_env(repo)
    assert outcome.ok is True
    assert plan["framework"] == "fastapi"
    assert plan["start_command"] == "uvicorn sample.main:app --host 127.0.0.1 --port 18000"
    assert plan["health_path"] == "/health"
    assert plan["migration_command"] == "alembic upgrade head"
    assert plan["seed_command"] == "python scripts/seed_demo.py"
    assert plan["expected_fingerprint"] == "Sample"
    assert ["GET", "/health"] in plan["routes"]
    assert ["GET", "/orders"] in plan["routes"]
    assert ["POST", "/orders"] in plan["routes"]
    assert plan["env_example_keys"] == ["DATABASE_URL", "JWT_SECRET"]
    assert plan["playbook_paths"] == ["docs/OPERATIONAL_PLAYBOOK.md"]
    assert plan["manifest"]["app_name"] == "sample-web"

    serialized = json.dumps(plan)
    assert "TOP_SECRET_NEVER_READ" not in serialized
    assert "supersecret_token_999" not in serialized
    assert "real_prod_secret" not in serialized

    # Task dispatch for env-discover
    tc = ToolchainRegistry.default().create("python")
    llm = LlamaServerClient()
    disc_task = TaskORM(
        id=42,
        goal_id=1,
        project_id=1,
        task_type="env-discover",
        target_path=".",
        state=TaskState.READY.value,
        current_tier=0,
        handoff_payload_json=json.dumps({"pipeline_preset": "ui-to-pr"}),
    )
    disp_out, disp_tier, disp_strat = execute_task(
        tc, repo, disc_task, llm, dry_run=False
    )
    assert disp_out.ok is True
    assert disp_tier == 0
    assert disp_strat == "env_discover"
    handoff = json.loads(disc_task.handoff_payload_json)
    assert handoff["pipeline_preset"] == "ui-to-pr"
    assert handoff["framework"] == "fastapi"

    # Task dispatch for ui-audit preserves expected_fingerprint when overriding health_url
    seen_envs: list[ProjectRuntimeEnv] = []

    class _RecordingAuditor:
        def run_audit(
            self, worktree: Path, *, runtime_env: ProjectRuntimeEnv, **kwargs: Any
        ) -> Any:
            seen_envs.append(runtime_env)
            return outcome

    ui_task = TaskORM(
        id=43,
        goal_id=1,
        project_id=1,
        task_type="ui-audit",
        target_path="http://127.0.0.1:18005",
        state=TaskState.READY.value,
        current_tier=0,
    )
    env_cfg_json = ProjectRuntimeEnv(
        expected_fingerprint="SAMPLE_APP",
        audit_manifest_path=".agents/audit_manifest.json",
    ).to_json()
    execute_task(
        tc,
        repo,
        ui_task,
        llm,
        dry_run=True,
        runtime_env_json=env_cfg_json,
        visual_audit=_RecordingAuditor(),
    )
    assert len(seen_envs) == 1
    assert seen_envs[0].health_url == "http://127.0.0.1:18005"
    assert seen_envs[0].expected_fingerprint == "SAMPLE_APP"
    assert seen_envs[0].audit_manifest_path == ".agents/audit_manifest.json"
