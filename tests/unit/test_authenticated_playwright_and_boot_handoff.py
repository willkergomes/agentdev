"""Unit tests for Wave 29: actor-authenticated Playwright, hydration, context & boot handoff."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from agentdev.application.task_dag import (
    apply_task_failure_handoff,
    parse_depends_on,
    parse_handoff_payload,
    spawn_boot_failure_handoff,
)
from agentdev.application.task_dispatch import execute_task
from agentdev.domain.models import TaskState
from agentdev.domain.runtime_env import AuditManifest, AuditScenarioSpec, AuthStepSpec
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.llm import LlamaServerClient, VisionInvocationResult
from agentdev.infrastructure.toolchains import ToolchainRegistry
from agentdev.infrastructure.visual import (
    PlaywrightVisualAuditAdapter,
    authenticated_playwright_capture,
    build_route_spec_context,
    perform_playwright_actor_auth,
    resolve_auth_credentials,
    wait_for_hydration,
)

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeLocator:
    def __init__(self, page: _FakePage, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _FakeLocator:
        return self

    def fill(self, value: str) -> None:
        self._page.filled.append((self._selector, value))

    def click(self) -> None:
        self._page.clicked.append(self._selector)

    def wait_for(self, *, state: str = "visible", timeout: int = 5000) -> None:
        self._page.waited.append((self._selector, state, timeout))
        if self._page.raise_on_wait:
            raise TimeoutError("hydration timeout")


class _FakePage:
    def __init__(self, *, raise_on_wait: bool = False) -> None:
        self.visited: list[str] = []
        self.filled: list[tuple[str, str]] = []
        self.clicked: list[str] = []
        self.waited: list[tuple[str, str, int]] = []
        self.headers: dict[str, str] = {}
        self.load_waits: int = 0
        self.viewports: list[dict[str, int]] = []
        self.screenshots: list[tuple[str, bool]] = []
        self.closed = False
        self.raise_on_wait = raise_on_wait

    def goto(self, url: str, **_kw: Any) -> Any:
        self.visited.append(url)
        return types.SimpleNamespace(status=200)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    def set_extra_http_headers(self, headers: dict[str, str]) -> None:
        self.headers.update(headers)

    def wait_for_load_state(self, _state: str = "load", **_kw: Any) -> None:
        self.load_waits += 1

    def set_viewport_size(self, vp: dict[str, int]) -> None:
        self.viewports.append(vp)

    def on(self, _event: str, _handler: Any) -> None:
        return None

    def screenshot(self, *, path: str, full_page: bool = False) -> None:
        self.screenshots.append((path, full_page))
        Path(path).write_bytes(_TINY_PNG)

    def close(self) -> None:
        self.closed = True


def test_resolve_auth_credentials_no_secret_leak() -> None:
    form = AuthStepSpec(
        kind="form_login", url="/login", username_env="APP_USER", password_env="APP_PASS"
    )
    ok, creds, err = resolve_auth_credentials(
        form, env={"APP_USER": "host@sample.dev", "APP_PASS": "s3cr3t-val"}
    )
    assert ok is True
    assert creds == {"username": "host@sample.dev", "password": "s3cr3t-val"}
    assert err == ""

    ok_miss, creds_miss, err_miss = resolve_auth_credentials(
        form, env={"APP_USER": "host@sample.dev"}
    )
    assert ok_miss is False
    assert creds_miss == {}
    assert "APP_PASS" in err_miss
    assert "host@sample.dev" not in err_miss

    pin = AuthStepSpec(kind="pin_entry", url="/pin", pin_env="GUEST_PIN")
    assert resolve_auth_credentials(pin, env={"GUEST_PIN": "9876"})[1] == {"pin": "9876"}
    assert resolve_auth_credentials(pin, env={})[0] is False

    hdr = AuthStepSpec(kind="header_token", header_name="X-Auth", token_env="API_TOK")
    assert resolve_auth_credentials(hdr, env={"API_TOK": "tok-123"})[1] == {"token": "tok-123"}
    assert resolve_auth_credentials(AuthStepSpec(kind="oauth_magic"), env={})[0] is False


def test_perform_playwright_actor_auth_and_hydration() -> None:
    p1 = _FakePage()
    ok1, _ = perform_playwright_actor_auth(
        p1, "http://127.0.0.1:18000",
        AuthStepSpec(kind="form_login", url="/login", username_env="U", password_env="P"),
        env={"U": "op@sample.dev", "P": "pass-123"},
    )
    assert ok1 is True
    assert p1.visited == ["http://127.0.0.1:18000/login"]
    assert [val for _, val in p1.filled] == ["op@sample.dev", "pass-123"]
    assert len(p1.clicked) == 1
    assert p1.load_waits == 1

    p2 = _FakePage()
    ok2, _ = perform_playwright_actor_auth(
        p2, "http://127.0.0.1:18000",
        AuthStepSpec(kind="pin_entry", url="/guest-pin", pin_env="PIN"),
        env={"PIN": "4321"},
    )
    assert ok2 is True
    assert p2.visited == ["http://127.0.0.1:18000/guest-pin"]
    assert [val for _, val in p2.filled] == ["4321"]

    p3 = _FakePage()
    ok3, _ = perform_playwright_actor_auth(
        p3, "http://127.0.0.1:18000",
        AuthStepSpec(kind="header_token", header_name="X-API-Key", token_env="TOK"),
        env={"TOK": "secret-token"},
    )
    assert ok3 is True
    assert p3.headers == {"X-API-Key": "Bearer secret-token"}

    wait_for_hydration(p1, "#app-ready", timeout_ms=1200)
    wait_for_hydration(p1, "", timeout_ms=900)
    assert p1.waited == [("#app-ready", "visible", 1200), ("body", "visible", 900)]

    p_timeout = _FakePage(raise_on_wait=True)
    wait_for_hydration(p_timeout, "#slow")  # must swallow timeout cleanly


def test_build_route_spec_context_blocks_vault_and_env(tmp_path: Path) -> None:
    (tmp_path / "docs" / "vault").mkdir(parents=True)
    (tmp_path / "specs").mkdir()
    (tmp_path / ".env").write_text("SECRET_KEY=do_not_leak\n", encoding="utf-8")
    (tmp_path / "docs" / "vault" / "secret.md").write_text(
        "COLD_VAULT_SECRET", encoding="utf-8"
    )
    (tmp_path / "specs" / "orders.md").write_bytes(
        "\ufeffOrders page must show active queue.".encode()
    )
    (tmp_path / "docs" / "PLAYBOOK.md").write_text("Check operator CTA contrast.", encoding="utf-8")

    manifest = AuditManifest(
        app_name="sample",
        scenarios=(
            AuditScenarioSpec(
                name="Orders", route="/orders", actor="operator",
                expected_text="Active Orders", spec_ref="specs/orders.md",
            ),
            AuditScenarioSpec(
                name="BlockedEnv", route="/env", actor="public", spec_ref=".env"
            ),
            AuditScenarioSpec(
                name="BlockedVault", route="/vault", actor="public",
                spec_ref="docs/vault/secret.md",
            ),
        ),
    )
    ctx = build_route_spec_context(
        tmp_path, manifest,
        playbook_paths=("docs/PLAYBOOK.md", "docs/vault/secret.md", ".env.local"),
        max_chars=500,
    )
    assert "Orders page must show active queue." in ctx
    assert "Check operator CTA contrast." in ctx
    assert "Active Orders" in ctx
    assert "do_not_leak" not in ctx
    assert "COLD_VAULT_SECRET" not in ctx
    assert len(ctx) <= 500


def test_authenticated_playwright_capture_isolated_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contexts: list[Any] = []

    class _FakeContext:
        def __init__(self) -> None:
            self.pages: list[_FakePage] = []
            self.closed = False

        def new_page(self) -> _FakePage:
            pg = _FakePage()
            self.pages.append(pg)
            return pg

        def close(self) -> None:
            self.closed = True

    class _FakeBrowser:
        def new_context(self) -> _FakeContext:
            ctx = _FakeContext()
            contexts.append(ctx)
            return ctx

        def close(self) -> None:
            return None

    fake_sync_api = types.ModuleType("playwright.sync_api")

    class _CtxMgr:
        def __enter__(self) -> Any:
            return types.SimpleNamespace(
                chromium=types.SimpleNamespace(launch=lambda **_kw: _FakeBrowser())
            )

        def __exit__(self, *_args: Any) -> None:
            return None

    fake_sync_api.sync_playwright = lambda: _CtxMgr()  # type: ignore[attr-defined]
    fake_pw = types.ModuleType("playwright")
    fake_pw.sync_api = fake_sync_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_pw)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)

    manifest = AuditManifest(
        actors=(AuthStepSpec(kind="pin_entry", url="/pin", pin_env="G_PIN"),),
        scenarios=(
            AuditScenarioSpec(name="Home", route="/", actor="public"),
            AuditScenarioSpec(
                name="Guest", route="/guest", actor="pin_entry", wait_for_selector="#menu"
            ),
        ),
    )
    caps = authenticated_playwright_capture(
        "http://127.0.0.1:18000", ("/",), ((1280, 720),), tmp_path / "arts",
        manifest=manifest, env={"G_PIN": "7777"},
    )
    assert len(caps) == 2
    assert len(contexts) == 2  # separate context for public vs pin_entry
    assert all(c.closed for c in contexts)
    # pin_entry context: page[0] authenticated once, page[1] hydrated #menu and took full_page shot
    assert contexts[1].pages[0].filled[0][1] == "7777"
    assert ("#menu", "visible", 5000) in contexts[1].pages[1].waited
    assert contexts[1].pages[1].screenshots[0][1] is True


def test_adapter_and_dispatch_forward_manifest_and_route_context(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "SPEC.md").write_text(
        "Host dashboard shows revenue KPI.", encoding="utf-8"
    )
    (tmp_path / "docs" / "OPERATIONAL_PLAYBOOK.md").write_text(
        "Verify mobile nav drawer.", encoding="utf-8"
    )
    manifest_dict = {
        "app_name": "sample",
        "expected_fingerprint": "Sample",
        "scenarios": [
            {
                "name": "Dashboard", "route": "/host", "actor": "public",
                "expected_text": "Revenue", "spec_ref": "docs/SPEC.md",
            }
        ],
    }
    (tmp_path / ".agents" / "audit_manifest.json").write_bytes(
        ("\ufeff" + json.dumps(manifest_dict)).encode("utf-8")
    )
    shot = tmp_path / "shot.png"
    shot.write_bytes(_TINY_PNG)
    prompts: list[str] = []

    def _vision(**kwargs: Any) -> VisionInvocationResult:
        prompts.append(str(kwargs.get("user_prompt") or ""))
        return VisionInvocationResult(ok=True, text='{"verified_ok": ["OK"]}', model="qwen-vl")

    auditor = PlaywrightVisualAuditAdapter(
        capture_fn=lambda *_a: [VisualViewportCapture("/host", (1280, 720), shot)],
        vision_fn=_vision,
        fingerprint_fn=lambda _u: ("<html>Sample</html>", {}),
    )
    task = TaskORM(
        id=9, goal_id=1, project_id=1, task_type="ui-audit",
        target_path="http://127.0.0.1:18000", state=TaskState.READY.value,
        handoff_payload_json=json.dumps({"playbook_paths": ["docs/OPERATIONAL_PLAYBOOK.md"]}),
    )
    out, _, _ = execute_task(
        ToolchainRegistry.default().create("python"),
        tmp_path,
        task,
        LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="qwen-vl"),
        dry_run=False,
        runtime_env_json=ProjectRuntimeEnv(expected_fingerprint="Sample").to_json(),
        artifacts_dir=tmp_path / "arts",
        visual_audit=auditor,
    )
    assert out.ok is True
    assert len(prompts) == 1
    assert "Host dashboard shows revenue KPI." in prompts[0]
    assert "Verify mobile nav drawer." in prompts[0]


def test_boot_failure_handoff_and_task_failure_router(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "handoff.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="UI", goal_type="ui-to-pr")
            session.add(goal)
            session.flush()
            t_up = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-up", target_path=".",
                handoff_payload_json=json.dumps({"log_excerpt": "ImportError: missing pkg"}),
            )
            t_ctx = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="context", target_path="docs/ctx.md"
            )
            session.add_all([t_up, t_ctx])
            session.commit()

            halted, msg, ids = apply_task_failure_handoff(
                session, task=t_up, goal=goal,
                failure_detail="App exited with status 1", tier=0,
            )
            assert halted is False
            assert len(ids) == 1
            assert "arch-plan" in msg
            assert t_up.state == TaskState.FAILED.value

            child = session.get(TaskORM, ids[0])
            assert child is not None
            assert child.task_type == "arch-plan"
            assert child.role_id == "architect"
            assert child.state == TaskState.READY.value
            assert parse_depends_on(child.depends_on_json) == [t_up.id]
            pl = parse_handoff_payload(child.handoff_payload_json)
            assert pl["source_type"] == "env-up"
            assert "App exited with status 1" in pl["error"]
            assert "ImportError: missing pkg" in pl["log_excerpt"]

            # Deduplicated on second call
            assert spawn_boot_failure_handoff(session, task=t_up, goal=goal) == []

            # Other task types return (False, "", [])
            assert apply_task_failure_handoff(session, task=t_ctx, goal=goal) == (False, "", [])
    finally:
        engine.dispose()
