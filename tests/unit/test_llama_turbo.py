"""Unit tests for v0.9.0 Turbo LlamaServerClient features and retry/token-budget wiring."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx

from agentdev.application.reflection_runner import (
    _SanitizedCloudClient,
    build_retry_llm_client,
    handle_oversized_scope,
    record_attempt_and_telemetry,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import LlmCallORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult, ServerProps
from agentdev.infrastructure.toolchains import PythonToolchainAdapter, ToolchainOutcome


def _make_mock_http(handler: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=handler)


def test_cache_prompt_and_cached_input_tokens_persisted(tmp_path: Path) -> None:
    captured_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            captured_payloads.append(body)
            return httpx.Response(
                200,
                json={
                    "model": "qwen2.5-coder-7b",
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                    "timings": {"cache_n": 95, "predicted_per_second": 19.5},
                },
            )
        return httpx.Response(404)

    client = LlamaServerClient(http_client=_make_mock_http(httpx.MockTransport(handler)))
    res = client.chat("sys", "usr", seed=42, stop=["\n```"])
    assert res.ok is True
    assert res.cached_input_tokens == 95
    assert res.tokens_per_sec == 19.5
    assert captured_payloads[0]["cache_prompt"] is True
    assert captured_payloads[0]["seed"] == 42
    assert captured_payloads[0]["stop"] == ["\n```"]

    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add(
                slug="demo", name="demo", local_path=str(tmp_path)
            )
            goal = GoalRepository(session).create(proj.id, "t", "docstrings")
            task = TaskRepository(session).create(
                goal.id, proj.id, "docstrings", "a.py", state=TaskState.READY.value
            )
            record_attempt_and_telemetry(
                session,
                project_id=proj.id,
                task=task,
                attempt_no=1,
                tier=1,
                strategy="ast_docstring",
                outcome=ToolchainOutcome(ok=True, detail="ok", llm_results=(res,)),
                duration_ms=500,
                reflection_decision="NONE",
                diff_unified=None,
                diff_lines=0,
            )
            session.commit()
            row = session.query(LlmCallORM).one()
            assert row.cached_input_tokens == 95
    finally:
        engine.dispose()


def test_response_format_fallback_on_400_and_422() -> None:
    calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": "unsupported response_format"})
        return httpx.Response(
            200,
            json={
                "model": "legacy-model",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 10,
                    "prompt_tokens_details": {"cached_tokens": 12},
                },
            },
        )

    client = LlamaServerClient(http_client=_make_mock_http(httpx.MockTransport(handler)))
    res = client.chat("sys", "usr", response_format={"type": "json_object"})
    assert res.ok is True
    assert res.text == '{"ok": true}'
    assert res.cached_input_tokens == 12
    assert len(calls) == 2
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]


def test_get_props_and_count_tokens_success_and_failure() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "default_generation_settings": {"n_ctx": 8192, "model": "qwen-14b"},
                    "total_slots": 2,
                },
            )
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3, 4, 5]})
        return httpx.Response(404)

    ok_client = LlamaServerClient(http_client=_make_mock_http(httpx.MockTransport(ok_handler)))
    props = ok_client.get_props()
    assert props == ServerProps(n_ctx=8192, total_slots=2, model_path="qwen-14b")
    assert ok_client.count_tokens("hello world") == 5

    def err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    err_client = LlamaServerClient(http_client=_make_mock_http(httpx.MockTransport(err_handler)))
    assert err_client.get_props() is None
    assert err_client.count_tokens("hello") is None


def test_handle_oversized_scope_triggers_split_via_token_budget(tmp_path: Path) -> None:
    target = tmp_path / "mod.py"
    target.write_text(
        "def alpha() -> int:\n    return 1\n\n"
        "def beta() -> int:\n    return 2\n\n"
        "def gamma() -> int:\n    return 3\n",
        encoding="utf-8",
    )
    mock_llm = MagicMock(spec=LlamaServerClient)
    mock_llm.get_props.return_value = ServerProps(n_ctx=1000, total_slots=1)
    mock_llm.count_tokens.return_value = 700  # > 65% of 1000 even though only 8 lines!

    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add(
                slug="tok", name="tok", local_path=str(tmp_path)
            )
            goal = GoalRepository(session).create(proj.id, "t", "docstrings")
            task = TaskRepository(session).create(
                goal.id,
                proj.id,
                "docstrings",
                "mod.py",
                state=TaskState.READY.value,
            )
            task.current_tier = 1
            session.flush()
            skip, msg = handle_oversized_scope(
                session,
                task=task,
                project=proj,
                worktree=tmp_path,
                default_llm=mock_llm,
                max_retries_per_tier=2,
                max_subtask_depth=2,
            )
            assert skip is True
            assert "700 tokens > 65% of n_ctx=1000" in msg
            assert task.state == TaskState.BLOCKED_HUMAN.value
    finally:
        engine.dispose()


def test_build_retry_llm_client_sampling_and_cloud_preservation() -> None:
    captured_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_prompts.append(body["messages"][-1]["content"])
        return httpx.Response(
            200,
            json={
                "model": "cloud-m",
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    base = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="local")
    c1 = build_retry_llm_client(base, 1)
    c2 = build_retry_llm_client(base, 2)
    c3 = build_retry_llm_client(base, 3)
    assert c1.default_temperature == 0.1 and c1.default_seed == 42
    assert c2.default_temperature == 0.2 and c2.default_seed == 44
    assert c3.default_temperature == 0.3 and c3.default_seed == 45

    cloud = _SanitizedCloudClient(
        base_url="https://api.example.com/v1",
        model="cloud-m",
        http_client=_make_mock_http(httpx.MockTransport(handler)),
    )
    cloud_r = build_retry_llm_client(cloud, 2)
    assert isinstance(cloud_r, _SanitizedCloudClient)
    assert cloud_r.default_seed == 44
    res = cloud_r.chat("sys", "API_SECRET=supersecretvalue123")
    assert res.ok is True
    assert captured_prompts
    assert "supersecretvalue123" not in captured_prompts[0]


def test_run_docstrings_passes_stop_sequences(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
    mock_llm = MagicMock(spec=LlamaServerClient)
    mock_llm.chat.return_value = LlmInvocationResult(
        ok=True,
        text="Return a greeting message.",
        model="local-model",
    )
    adapter = PythonToolchainAdapter()
    outcome = adapter.run_docstrings(tmp_path, "sample.py", mock_llm, dry_run=True)
    assert outcome.ok is True
    assert mock_llm.chat.call_args.kwargs["stop"] == ("\n```", "\n\ndef ", "\n\nclass ")


def test_llama_client_with_sampling_preserves_httpx_adapter() -> None:
    from agentkit.budget import SamplingParams

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "qwen",
                "choices": [{"message": {"content": f"t={body['temperature']},s={body['seed']}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    base = LlamaServerClient(http_client=_make_mock_http(httpx.MockTransport(handler)))
    cloned = base.with_sampling(SamplingParams(temperature=0.25, seed=99))
    assert isinstance(cloned, LlamaServerClient)
    res = cloned.chat("sys", "usr")
    assert res.ok is True
    assert res.text == "t=0.25,s=99"


def test_adapt_http_client_and_task_dispatch_branches(tmp_path: Path) -> None:
    import pytest

    from agentdev.application.task_dispatch import execute_task
    from agentdev.infrastructure.db.models import TaskORM
    from agentdev.infrastructure.llm.llama_server import (
        HttpResponse,
        _adapt_http_client,
        _HttpxTransportAdapter,
    )

    class _NativeTransport:
        def request(
            self,
            method: str,
            url: str,
            *,
            json_body: dict[str, object] | None = None,
            headers: dict[str, str] | None = None,
            timeout: float = 30.0,
        ) -> HttpResponse:
            return HttpResponse(200, b"{}")

    native = _NativeTransport()
    assert _adapt_http_client(None) is None
    assert _adapt_http_client(native) is native
    with pytest.raises(ValueError, match="Unsupported HTTP method"):
        _HttpxTransportAdapter(MagicMock()).request("DELETE", "http://example.com")

    tc = MagicMock(spec=PythonToolchainAdapter)
    tc.run_coverage_tests.return_value = ToolchainOutcome(ok=True, detail="cov ok")
    tc.run_code_edit.return_value = ToolchainOutcome(ok=True, detail="edit ok")
    llm = MagicMock(spec=LlamaServerClient)

    t_cov = TaskORM(
        goal_id=1, project_id=1, task_type="coverage-tests",
        target_path="a.py", target_symbol="alpha,beta", current_tier=1,
    )
    out_cov, tier_cov, strat_cov = execute_task(tc, tmp_path, t_cov, llm, dry_run=True)
    assert out_cov.ok is True and tier_cov == 1 and strat_cov == "isolated_test_file"
    assert tc.run_coverage_tests.call_args.kwargs["allowed_symbols"] == frozenset(
        {"alpha", "beta"}
    )

    t_bug = TaskORM(
        goal_id=1, project_id=1, task_type="bugfix",
        target_path="a.py", target_symbol="symbols:alpha", current_tier=1,
    )
    out_bug, tier_bug, strat_bug = execute_task(tc, tmp_path, t_bug, llm, dry_run=True)
    assert out_bug.ok is True and tier_bug == 1 and strat_bug == "search_replace"
    assert "Focus strictly on symbols (alpha)" in tc.run_code_edit.call_args.args[2]

    t_unk = TaskORM(
        goal_id=1, project_id=1, task_type="unknown", target_path="a.py", current_tier=0,
    )
    out_unk, _, strat_unk = execute_task(tc, tmp_path, t_unk, llm, dry_run=True)
    assert out_unk.ok is False and strat_unk == "none"

    from agentdev.application.reflection_runner import gate_name_for_strategy

    assert gate_name_for_strategy("ast_docstring") == "ast_guard+ruff"
    assert gate_name_for_strategy("isolated_test_file") == "pytest-cov+ruff+pytest"
    assert gate_name_for_strategy("search_replace") == "search_replace+ast+ruff"
    assert gate_name_for_strategy("docs_draft") == "docs_guard"
    assert gate_name_for_strategy("tier0_tool") == "ruff"

    t_ctx = TaskORM(
        goal_id=1, project_id=1, task_type="context", target_path="docs/ctx.md", current_tier=0,
    )
    tc.run_context.return_value = ToolchainOutcome(ok=True, detail="ctx ok")
    assert execute_task(tc, tmp_path, t_ctx, llm, dry_run=True)[2] == "tier0_tool"

    t_lint = TaskORM(
        goal_id=1, project_id=1, task_type="lint-fix", target_path="a.py", current_tier=0,
    )
    tc.run_lint_fix.return_value = ToolchainOutcome(ok=True, detail="lint ok")
    assert execute_task(tc, tmp_path, t_lint, llm, dry_run=True)[2] == "tier0_tool"

    t_doc = TaskORM(
        goal_id=1, project_id=1, task_type="docs-draft", target_path="a.py", current_tier=1,
    )
    tc.run_docs_draft.return_value = ToolchainOutcome(ok=True, detail="draft ok")
    assert execute_task(tc, tmp_path, t_doc, llm, dry_run=True)[2] == "docs_draft"
