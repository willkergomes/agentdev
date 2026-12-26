"""Unit tests for v0.11.0 FIM /infill docstrings and live GPU/slots sidebar telemetry."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import httpx

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import AttemptORM, LlmCallORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import (
    LlamaServerClient,
    LlmInvocationResult,
    ServerLiveTelemetry,
)
from agentdev.infrastructure.toolchains import PythonToolchainAdapter
from agentdev.ui.telemetry import load_sidebar_llm_telemetry


def test_infill_success_and_error_fallback() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/infill":
            return httpx.Response(
                200,
                json={
                    "content": "Return the sum of two ints.",
                    "tokens_evaluated": 40,
                    "tokens_predicted": 8,
                    "timings": {"cache_n": 30, "predicted_per_second": 22.0},
                },
            )
        return httpx.Response(404)

    ok_client = LlamaServerClient(
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler))
    )
    res = ok_client.infill("def add(a, b):\n    \"\"\"", "\"\"\"\n    return a + b")
    assert res.ok is True
    assert res.text == "Return the sum of two ints."
    assert res.cached_input_tokens == 30
    assert res.tokens_per_sec == 22.0

    def err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    err_client = LlamaServerClient(
        http_client=httpx.Client(transport=httpx.MockTransport(err_handler))
    )
    err_res = err_client.infill("pre", "suf")
    assert err_res.ok is False
    assert "FIM /infill request failed" in (err_res.error or "")


def test_run_docstrings_fim_and_transparent_chat_fallback(tmp_path: Path) -> None:
    target = tmp_path / "math_ops.py"
    target.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    # 1) FIM succeeds -> chat() is NOT called
    llm_ok = MagicMock(spec=LlamaServerClient)
    llm_ok.infill.return_value = LlmInvocationResult(
        ok=True, text="Add two integers.", model="qwen-fim"
    )
    out_ok = PythonToolchainAdapter().run_docstrings(
        tmp_path, "math_ops.py", llm_ok, dry_run=True, use_fim=True
    )
    assert out_ok.ok is True
    llm_ok.infill.assert_called_once()
    llm_ok.chat.assert_not_called()

    # 2) FIM fails -> transparently falls back to chat()
    llm_fb = MagicMock(spec=LlamaServerClient)
    llm_fb.infill.return_value = LlmInvocationResult(ok=False, text="", model="qwen-fim")
    llm_fb.chat.return_value = LlmInvocationResult(
        ok=True, text="Add two integers via fallback.", model="qwen-chat"
    )
    out_fb = PythonToolchainAdapter().run_docstrings(
        tmp_path, "math_ops.py", llm_fb, dry_run=True, use_fim=True
    )
    assert out_fb.ok is True
    llm_fb.infill.assert_called_once()
    llm_fb.chat.assert_called_once()


def test_get_live_telemetry_and_offline_fallback() -> None:
    def online_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "default_generation_settings": {"n_ctx": 8192, "model": "qwen2.5-coder-14b"},
                    "total_slots": 2,
                },
            )
        if request.url.path == "/slots":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 0,
                        "is_processing": True,
                        "n_ctx": 8192,
                        "n_past": 1500,
                        "timings": {"predicted_per_second": 20.5},
                    },
                    {"id": 1, "is_processing": False, "n_ctx": 8192, "n_past": 500},
                ],
            )
        return httpx.Response(404)

    online = LlamaServerClient(
        http_client=httpx.Client(transport=httpx.MockTransport(online_handler))
    )
    tel = online.get_live_telemetry()
    assert tel.online is True
    assert tel.n_ctx == 8192
    assert tel.busy_slots == 1
    assert tel.total_slots == 2
    assert tel.kv_cached_tokens == 2000
    assert tel.tokens_per_sec == 20.5

    def off_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    offline = LlamaServerClient(
        http_client=httpx.Client(transport=httpx.MockTransport(off_handler))
    )
    assert offline.get_live_telemetry() == ServerLiveTelemetry(online=False)


def test_load_sidebar_llm_telemetry_aggregates_db_and_live(tmp_path: Path) -> None:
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
            att = AttemptORM(
                task_id=task.id,
                attempt_no=1,
                tier=1,
                edit_strategy="ast_docstring",
                outcome="PASS",
            )
            session.add(att)
            session.flush()
            session.add(
                LlmCallORM(
                    attempt_id=att.id,
                    project_id=proj.id,
                    tier=1,
                    provider="llama-server",
                    model="qwen",
                    input_tokens=100,
                    cached_input_tokens=80,
                    output_tokens=20,
                    tokens_per_sec=18.0,
                )
            )
            session.commit()

            mock_llm = MagicMock(spec=LlamaServerClient)
            mock_llm.model = "qwen-live"
            mock_llm.get_live_telemetry.return_value = ServerLiveTelemetry(
                online=True,
                model="qwen-live",
                n_ctx=8192,
                total_slots=1,
                busy_slots=1,
                kv_cached_tokens=1234,
                tokens_per_sec=21.2,
            )
            sidebar = load_sidebar_llm_telemetry(session, llm_client=mock_llm)
            assert sidebar.online is True
            assert sidebar.total_cached_tokens_db == 80
            assert sidebar.avg_tps_db == 18.0
            assert sidebar.live_kv_cache_tokens == 1234
            assert sidebar.busy_slots == 1
    finally:
        engine.dispose()
