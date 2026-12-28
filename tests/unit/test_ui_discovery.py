"""Unit tests for Wave 32: Tier 0 `ui-discovery` crawler, domain logic & handoffs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agentdev.application import reflection_runner, runner
from agentdev.application import task_dispatch_ui as td_ui
from agentdev.application.pr_review_council import _ROLES
from agentdev.application.task_dispatch import execute_task
from agentdev.domain.factory_pipeline import FACTORY_PIPELINE_PRESETS
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset
from agentdev.domain.runtime_env import AuditManifest, AuditScenarioSpec, AuthStepSpec
from agentdev.domain.ui_discovery import (
    DiscoveredAuthForm,
    DiscoveredRoute,
    UiDiscoveryReport,
    extract_html_ui_signals,
    is_crawlable_route,
    merge_discovered_into_manifest,
    select_suggested_audit_routes,
)
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.db.repositories import GoalRepository, ProjectRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import PythonToolchainAdapter, ToolchainOutcome
from agentdev.infrastructure.visual import crawl_live_ui


class _CaptureVisualAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run_audit(self, worktree: Path, **kwargs: Any) -> ToolchainOutcome:
        self.calls.append({"worktree": worktree, **kwargs})
        return ToolchainOutcome(ok=True, detail="Visual audit OK")


def test_extract_html_ui_signals_login_pin_selectors_and_links() -> None:
    html = """
    <html><head><title>  Demo   App </title></head>
    <body>
      <main id="app" data-testid="shell" hx-get="/partials/nav">
        <div id="root" data-testid="root-node"></div>
        <a href="/about">About</a>
        <a href="/pricing#plans">Pricing</a>
        <a href="/assets/app.css">CSS</a>
        <a href="/api/v1/items">API</a>
        <a href="/docs">Docs</a>
        <a href="/redoc">Redoc</a>
        <a href="/openapi.json">OpenAPI</a>
        <a href="mailto:test@example.com">Mail</a>
        <a href="javascript:void(0)">JS</a>
        <a href="https://external.example/other">External</a>
        <form action="/login" method="post">
          <input type="hidden" name="csrf_token" value="DO_NOT_KEEP">
          <input type="email" name="email">
          <input type="password" name="password">
        </form>
      </main>
    </body></html>
    """
    dr = extract_html_ui_signals(
        html, route="/login", final_url="http://127.0.0.1:8000/login", status_code=200
    )
    assert dr.title == "Demo App"
    assert dr.requires_auth is True
    assert dr.redirected_to == ""
    assert dr.nav_links == ("/about", "/pricing")
    assert dr.auth_form is not None
    assert dr.auth_form.kind == "form_login"
    assert dr.auth_form.action_url == "http://127.0.0.1:8000/login"
    assert dr.auth_form.method == "POST"
    assert dr.auth_form.username_field == "email"
    assert dr.auth_form.password_field == "password"
    assert dr.auth_form.csrf_field == "csrf_token"
    assert "DO_NOT_KEEP" not in json.dumps(dr.to_dict())
    for sel in ("main", "#app", "#root", '[data-testid="shell"]', "[hx-get]"):
        assert sel in dr.hydration_selectors

    pin_html = '<form action="/guest"><input type="password" name="guest_pin">'
    pin_dr = extract_html_ui_signals(
        pin_html, route="/guest", final_url="http://127.0.0.1:8000/guest", status_code=200
    )
    assert pin_dr.auth_form is not None
    assert pin_dr.auth_form.kind == "pin_entry"
    assert pin_dr.auth_form.pin_field == "guest_pin"
    assert pin_dr.auth_form.password_field == ""

    assert is_crawlable_route("/img/logo.png") is False
    assert is_crawlable_route("/api/health") is False
    assert is_crawlable_route("/settings") is True

    rep = UiDiscoveryReport(
        base_url="http://127.0.0.1:8000",
        app_title="Demo App",
        routes=(dr, pin_dr),
        discovered_auth_forms=(dr.auth_form, pin_dr.auth_form),
        suggested_audit_routes=("/login", "/guest"),
    )
    assert UiDiscoveryReport.from_dict(rep.to_dict()) == rep
    assert UiDiscoveryReport.from_dict(None) == UiDiscoveryReport(base_url="")


def test_select_suggested_audit_routes_and_non_destructive_merge() -> None:
    routes = (
        DiscoveredRoute(route="/admin", status_code=200, redirected_to="/login", requires_auth=True),  # noqa: E501
        DiscoveredRoute(route="/about", status_code=200, hydration_selectors=("#app",)),
        DiscoveredRoute(route="/", status_code=200, hydration_selectors=("main",)),
        DiscoveredRoute(route="/about", status_code=200),
        DiscoveredRoute(route="/login", status_code=200, requires_auth=True),
        DiscoveredRoute(route="/boom", status_code=500),
        DiscoveredRoute(route="/data", status_code=200, is_html=False),
        DiscoveredRoute(route="/p1", status_code=200),
        DiscoveredRoute(route="/p2", status_code=200),
    )
    assert select_suggested_audit_routes(routes, max_routes=0) == ()
    suggested = select_suggested_audit_routes(routes, max_routes=4)
    assert suggested == ("/", "/about", "/p1", "/p2")

    manifest = AuditManifest(
        app_name="CustomApp",
        expected_fingerprint="FP1",
        actors=(AuthStepSpec(kind="form_login", url="/custom-login",
                             username_env="MY_USER", password_env="MY_PASS"),),
        scenarios=(AuditScenarioSpec(name="keep-home", route="/", actor="public",
                                     wait_for_selector="#custom"),),
    )
    report = UiDiscoveryReport(
        base_url="http://127.0.0.1:8000",
        app_title="DiscoveredTitle",
        routes=routes,
        discovered_auth_forms=(
            DiscoveredAuthForm(action_url="/login", kind="form_login",
                               username_field="email", password_field="password"),
            DiscoveredAuthForm(action_url="/pin", kind="pin_entry", pin_field="pin"),
        ),
        suggested_audit_routes=("/", "/about"),
    )
    merged = merge_discovered_into_manifest(manifest, report)
    assert merged.app_name == "CustomApp"
    assert merged.expected_fingerprint == "FP1"
    assert len(merged.actors) == 2
    assert merged.actors[0].username_env == "MY_USER"
    assert merged.actors[1].kind == "pin_entry"
    assert merged.actors[1].pin_env == "AGENTDEV_AUDIT_PIN"
    assert [s.route for s in merged.scenarios] == ["/", "/about"]
    assert merged.scenarios[0].name == "keep-home"
    assert merged.scenarios[0].wait_for_selector == "#custom"
    assert merged.scenarios[1].wait_for_selector == "#app"

    empty_merged = merge_discovered_into_manifest(AuditManifest(), UiDiscoveryReport(
        base_url="http://127.0.0.1:8000",
        app_title="AutoTitle",
        discovered_auth_forms=(DiscoveredAuthForm(action_url="/login", kind="form_login"),),
        suggested_audit_routes=("/",),
    ))
    assert empty_merged.app_name == "AutoTitle"
    assert empty_merged.actors[0].username_env == "AGENTDEV_AUDIT_USER"
    assert empty_merged.actors[0].password_env == "AGENTDEV_AUDIT_PASS"


def test_crawl_live_ui_bfs_redirects_static_skip_and_guards() -> None:
    for bad in ("", "ftp://example.com", "localhost:8000", "http://"):
        with pytest.raises(ValueError):
            crawl_live_ui(bad)

    methods: list[str] = []
    pages: dict[str, tuple[int, str, dict[str, str]]] = {
        "/": (
            200,
            "<title>Home</title><main><a href='/about'>A</a><a href='/admin'>B</a>"
            "<a href='/app.js'>JS</a><a href='/api/ping'>API</a><a href='/blob'>Blob</a>"
            "<a href='/secret'>S</a><a href='/err'>E</a></main>",
            {"content-type": "text/html"},
        ),
        "/about": (
            200,
            "<title>About</title><div id='app'><a href='/extra'>X</a></div>",
            {"content-type": "text/html"},
        ),
        "/login": (
            200,
            "<title>Sign in</title><form action='/login' method='post'>"
            "<input name='username'><input type='password' name='password'></form>",
            {"content-type": "text/html"},
        ),
        "/blob": (200, '{"ok": true}', {"content-type": "application/json"}),
        "/secret": (403, "Forbidden", {"content-type": "text/plain"}),
        "/extra": (200, "<title>Extra</title>", {"content-type": "text/html"}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        path = request.url.path
        if path == "/admin":
            return httpx.Response(302, headers={"location": "/login"})
        if path == "/err":
            raise httpx.ConnectError("boom", request=request)
        status, body, headers = pages[path]
        return httpx.Response(status, text=body, headers=headers)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        report = crawl_live_ui(
            "http://test.local/", seed_routes=("/", "/items/{id}", "/app.css"),
            max_routes=8, expected_fingerprint="Home", http_client=client,
        )
        assert set(methods) == {"GET"}
        assert report.app_title == "Home"
        by_route = {r.route: r for r in report.routes}
        assert "/app.js" not in by_route and "/api/ping" not in by_route
        assert "/items/{id}" not in by_route and "/app.css" not in by_route
        assert by_route["/admin"].requires_auth is True
        assert by_route["/admin"].redirected_to == "/login"
        assert by_route["/blob"].is_html is False
        assert by_route["/secret"].requires_auth is True
        assert by_route["/err"].status_code == 0
        assert len(report.discovered_auth_forms) == 1
        assert report.discovered_auth_forms[0].kind == "form_login"
        assert "/admin" not in report.suggested_audit_routes
        assert report.suggested_audit_routes[:2] == ("/", "/about")

        with pytest.raises(RuntimeError, match="fingerprint mismatch"):
            crawl_live_ui(
                "http://test.local", expected_fingerprint="WRONG_APP", http_client=client
            )
    finally:
        client.close()


def test_task_dispatch_ui_discovery_to_ui_audit_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = init_database(tmp_path / "state.db")
    factory = create_session_factory(engine)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    arts_dir = tmp_path / "artifacts"
    captured_seeds: list[tuple[str, tuple[str, ...]]] = []

    def fake_crawl(base_url: str, **kwargs: Any) -> UiDiscoveryReport:
        captured_seeds.append((base_url, tuple(kwargs.get("seed_routes", ()))))
        return UiDiscoveryReport(
            base_url=base_url,
            app_title="Sample Demo",
            routes=(
                DiscoveredRoute(route="/", status_code=200, hydration_selectors=("main",)),
                DiscoveredRoute(route="/pricing", status_code=200, hydration_selectors=("#app",)),
            ),
            discovered_auth_forms=(
                DiscoveredAuthForm(action_url=f"{base_url}/login", kind="form_login",
                                   username_field="email", password_field="password"),
            ),
            suggested_audit_routes=("/", "/pricing"),
        )

    monkeypatch.setattr(td_ui, "crawl_live_ui", fake_crawl)

    try:
        with factory() as session:
            proj = ProjectRepository(session).add("sample", "Sample", str(repo_dir))
            goal = GoalRepository(session).create(
                proj.id, "Discover->Audit", "full-ui-to-pr",
                branch_group_slug="disc", base_branch="main",
            )
            t_env = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-discover", target_path=".",
                state=TaskState.SUCCEEDED.value,
                handoff_payload_json=json.dumps({
                    "routes": [["GET", "/"], ["GET", "/pricing"], ["GET", "/items/{id}"],
                               ["POST", "/submit"]],
                }),
            )
            t_disc = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-discovery", target_path="/",
                state=TaskState.READY.value, handoff_payload_json="{}",
            )
            t_audit = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit", target_path="/",
                state=TaskState.READY.value, handoff_payload_json="{}",
            )
            session.add_all([t_env, t_disc, t_audit])
            session.commit()

            tc, llm = PythonToolchainAdapter(), LlamaServerClient()
            # Fail-closed when no health_url / active env exists
            fail_out, fail_tier, fail_strat = execute_task(
                tc, repo_dir, t_disc, llm, dry_run=True, session_factory=factory,
                artifacts_dir=arts_dir,
            )
            assert fail_out.ok is False and fail_tier == 0 and fail_strat == "ui_discovery"

            # Succeeds with live health_url, filtering out {id} & POST routes
            env_json = ProjectRuntimeEnv(health_url="http://127.0.0.1:18080/health").to_json()
            ok_out, ok_tier, ok_strat = execute_task(
                tc, repo_dir, t_disc, llm, dry_run=True, runtime_env_json=env_json,
                session_factory=factory, artifacts_dir=arts_dir,
            )
            assert ok_out.ok is True and ok_tier == 0 and ok_strat == "ui_discovery"
            assert captured_seeds[0] == ("http://127.0.0.1:18080", ("/", "/pricing"))
            assert (arts_dir / "ui-discovery.json").is_file()
            disc_pl = json.loads(t_disc.handoff_payload_json)
            assert disc_pl["ui_discovery"]["suggested_audit_routes"] == ["/", "/pricing"]

            t_disc.state = TaskState.SUCCEEDED.value
            session.commit()

            # ui-audit merges ui-discovery report and adopts suggested routes
            auditor = _CaptureVisualAudit()
            a_out, _, a_strat = execute_task(
                tc, repo_dir, t_audit, llm, dry_run=True, runtime_env_json=env_json,
                visual_audit=auditor, session_factory=factory, artifacts_dir=arts_dir,
            )
            assert a_out.ok is True and a_strat == "visual_audit"
            call = auditor.calls[0]
            assert call["runtime_env"].audit_routes == ("/", "/pricing")
            assert isinstance(call["audit_manifest"], AuditManifest)
            assert len(call["audit_manifest"].actors) == 1
            assert [s.route for s in call["audit_manifest"].scenarios] == ["/", "/pricing"]

            # Custom manifest scenarios preserve explicit env.audit_routes
            custom_env = ProjectRuntimeEnv(
                health_url="http://127.0.0.1:18080/health", audit_routes=("/",)
            ).to_json()
            t_audit_custom = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit", target_path="/",
                state=TaskState.READY.value,
                handoff_payload_json=json.dumps({
                    "manifest": {"scenarios": [{"name": "only-root", "route": "/"}]}
                }),
            )
            session.add(t_audit_custom)
            session.commit()
            execute_task(
                tc, repo_dir, t_audit_custom, llm, dry_run=True, runtime_env_json=custom_env,
                visual_audit=auditor, session_factory=factory, artifacts_dir=arts_dir,
            )
            assert auditor.calls[1]["runtime_env"].audit_routes == ("/",)

            # ValueError/RuntimeError from crawler fails cleanly
            def boom(_url: str, **_kw: Any) -> UiDiscoveryReport:
                raise RuntimeError("fingerprint mismatch")

            monkeypatch.setattr(td_ui, "crawl_live_ui", boom)
            err_out, _, _ = execute_task(
                tc, repo_dir, t_disc, llm, dry_run=True, runtime_env_json=env_json,
                session_factory=factory, artifacts_dir=arts_dir,
            )
            assert err_out.ok is False and "fingerprint mismatch" in err_out.detail
    finally:
        engine.dispose()


def test_pipeline_personas_tier0_and_reexports() -> None:
    assert FACTORY_PIPELINE_PRESETS["full-ui-to-pr"] == (
        "env-discover", "env-up", "ui-discovery", "ui-audit", "qa-verify", "pr-council", "env-down",
    )
    assert len(FACTORY_PIPELINE_PRESETS["full-ui-to-pr"]) == 7
    assert _ROLES["ui-discovery"] == "designer"
    assert "ui-discovery" in runner._TIER0_TASK_TYPES
    for role in ("designer", "qa", "devops", "product_manager"):
        assert "ui-discovery" in get_persona_preset(role).allowed_task_types
    assert hasattr(reflection_runner, "_SanitizedCloudClient")
    assert hasattr(reflection_runner, "build_retry_llm_client")
    assert hasattr(reflection_runner, "build_escalation_llm_client")
