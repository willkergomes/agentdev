"""Unit tests for Wave 30.2: Cloud Vision routing via agentkit TieredBudgetRouter & gate naming."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from agentkit.budget import (
    AccountProfile,
    ActualUsage,
    CallSpec,
    ErrorKind,
    MediaItem,
    ProviderCallError,
    ProviderError,
    ProviderResponse,
)

from agentdev.application.reflection_runner import (
    gate_name_for_strategy,
    record_attempt_and_telemetry,
)
from agentdev.domain.llm_stacks import LlmProfileSpec, get_llm_preset
from agentdev.domain.models import FailureCategory, TaskState, TierLevel
from agentdev.domain.runtime import LocalRuntimeSpec
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GateRunORM, GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import (
    GatewayLlmAdapter,
    LlamaServerClient,
    TieredModelGateway,
    TierProfileConfig,
    build_gateway_for_tier,
    build_tier_profile_configs,
)
from agentdev.infrastructure.toolchains import ToolchainOutcome
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _VisionStubProvider:
    def __init__(
        self,
        *,
        text: str = '{"verified_ok": ["Clean"]}',
        error_kind: ErrorKind | None = None,
        error_msg: str = "HTTP 503",
    ) -> None:
        self._text = text
        self._error_kind = error_kind
        self._error_msg = error_msg
        self.calls: int = 0
        self.last_spec: CallSpec | None = None

    def invoke(self, profile: AccountProfile, spec: CallSpec) -> ProviderResponse:
        del profile
        self.calls += 1
        self.last_spec = spec
        if self._error_kind is not None:
            raise ProviderCallError(
                ProviderError(kind=self._error_kind, message=self._error_msg)
            )
        return ProviderResponse(
            text=self._text,
            usage=ActualUsage(input_tokens=120, output_tokens=40, cost_usd=0.0),
        )

    def classify_error(self, exc: BaseException) -> ProviderError:
        return ProviderError(kind=ErrorKind.NETWORK, message=str(exc))


def test_gemini_vision_presets_and_supports_vision_mapping() -> None:
    preset = {p.profile_id: p for p in get_llm_preset("gemini-efficiency")}
    assert preset["gemini-t2-lite"].requires_vision is True
    assert preset["gemini-t2-flash"].requires_vision is True
    assert preset["gemini-t3-pro"].requires_vision is True

    hybrid = get_llm_preset("hybrid-gemini-openrouter")
    local_mmproj = LlmProfileSpec(
        profile_id="local-mmproj",
        tier=TierLevel.LOCAL,
        provider="llama_server",
        model="qwen-vl",
        local_runtime=LocalRuntimeSpec(mmproj_path="mmproj-f16.gguf"),
    )
    configs = build_tier_profile_configs(
        [*hybrid, local_mmproj],
        env={"GEMINI_API_KEY": "gem-k", "OPENROUTER_API_KEY": "or-k"},
    )
    by_id = {c.profile.profile_id: c for c in configs}
    assert by_id["gemini-t2-lite"].profile.supports_vision is True
    assert by_id["gemini-t2-flash"].profile.supports_vision is True
    assert by_id["gemini-t3-pro"].profile.supports_vision is True
    assert by_id["local-mmproj"].profile.supports_vision is True
    assert by_id["openrouter-t2-free"].profile.supports_vision is False
    assert by_id["local-llama"].profile.supports_vision is False


@pytest.mark.parametrize("err_kind", [ErrorKind.PROVIDER_5XX, ErrorKind.TRANSIENT_RATE_LIMIT])
def test_gateway_multimodal_failover_on_503_and_429(tmp_path: Path, err_kind: ErrorKind) -> None:
    flash_prof = AccountProfile(
        profile_id="gemini-t2-flash",
        provider="gemini",
        account_id="free",
        model="gemini-3.8-flash",
        tier="free",
        priority=-1,
        supports_vision=True,
    )
    lite_prof = AccountProfile(
        profile_id="gemini-t2-lite",
        provider="gemini",
        account_id="free",
        model="gemini-3.5-flash-lite",
        tier="free",
        priority=10,
        supports_vision=True,
    )
    text_only_prof = AccountProfile(
        profile_id="openrouter-t2-free",
        provider="openai_compat",
        account_id="free",
        model="qwen-coder",
        tier="free",
        priority=-5,
        supports_vision=False,
    )
    flash_prov = _VisionStubProvider(error_kind=err_kind, error_msg=f"sim {err_kind.value}")
    lite_prov = _VisionStubProvider(text='{"verified_ok": ["Fallback ok"]}')
    text_prov = _VisionStubProvider(text="should never be called")

    gw = TieredModelGateway(
        tmp_path / "ledger.db",
        [
            TierProfileConfig(TierLevel.CLOUD_FREE, text_only_prof, text_prov),
            TierProfileConfig(TierLevel.CLOUD_FREE, flash_prof, flash_prov),
            TierProfileConfig(TierLevel.CLOUD_FREE, lite_prof, lite_prov),
        ],
    )
    try:
        shot = tmp_path / "shot.png"
        shot.write_bytes(_TINY_PNG)
        adapter = GatewayLlmAdapter(gw, tier=TierLevel.CLOUD_FREE, model="gemini-3.8-flash")

        # Missing screenshot fails closed before touching any provider
        missing = adapter.chat_vision("sys", "usr", [tmp_path / "missing.png"])
        assert missing.ok is False
        assert "Screenshot not found" in (missing.error or "")
        assert flash_prov.calls == 0 and lite_prov.calls == 0

        # First call hits gemini-t2-flash (priority -1), gets 503/429, auto-fails over to lite
        res = adapter.chat_vision(
            "sys",
            "Inspect DB=postgresql://u:topsecret@host/db",
            [shot],
        )
        assert res.ok is True
        assert res.model == "gemini-3.5-flash-lite"
        assert res.redactions_count >= 1
        assert flash_prov.calls == 1
        assert lite_prov.calls == 1
        assert text_prov.calls == 0
        assert lite_prov.last_spec is not None
        assert lite_prov.last_spec.requires_vision is True
        assert len(lite_prov.last_spec.media_items) == 1
        assert isinstance(lite_prov.last_spec.media_items[0], MediaItem)
        assert lite_prov.last_spec.media_items[0].kind == "image"
        assert lite_prov.last_spec.media_items[0].mime_type == "image/png"
        assert lite_prov.last_spec.media_items[0].data_bytes == _TINY_PNG
        assert "topsecret" not in lite_prov.last_spec.prompt_text

        # Second call within cooldown goes straight to lite without retrying open breaker
        res2 = adapter.chat_vision("sys", "Check again", [shot])
        assert res2.ok is True
        assert res2.model == "gemini-3.5-flash-lite"
        assert flash_prov.calls == 1
        assert lite_prov.calls == 2
    finally:
        gw.close()


def test_gateway_multimodal_all_vision_profiles_fail_preserves_transient_error(
    tmp_path: Path,
) -> None:
    p1 = AccountProfile(
        profile_id="v1", provider="gemini", account_id="a", model="m1", tier="free",
        priority=-1, supports_vision=True,
    )
    p2 = AccountProfile(
        profile_id="v2", provider="gemini", account_id="a", model="m2", tier="free",
        priority=10, supports_vision=True,
    )
    gw = TieredModelGateway(
        tmp_path / "ledger.db",
        [
            TierProfileConfig(
                TierLevel.CLOUD_FREE, p1, _VisionStubProvider(error_kind=ErrorKind.PROVIDER_5XX)
            ),
            TierProfileConfig(
                TierLevel.CLOUD_FREE, p2, _VisionStubProvider(error_kind=ErrorKind.PROVIDER_5XX)
            ),
        ],
    )
    try:
        res = gw.invoke(
            tier=TierLevel.CLOUD_FREE,
            system_prompt="sys",
            user_prompt="check",
            media=[MediaItem(kind="image", mime_type="image/png", data_bytes=_TINY_PNG)],
            requires_vision=True,
        )
        assert res.ok is False
        assert res.failure_category == FailureCategory.INFRA_TRANSIENT
        assert "503" in (res.error or "")
    finally:
        gw.close()


def test_preferred_profile_priority_override_and_playwright_uses_chat_vision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            LlmProfileRepository(session).seed_defaults_if_empty("gemini-efficiency")
            session.commit()

            adapter = build_gateway_for_tier(
                session,
                TierLevel.CLOUD_FREE,
                ledger_path=tmp_path / "ledger.db",
                env={"GEMINI_API_KEY": "test-gem"},
                preferred_profile_id="gemini-t2-flash",
            )
            assert adapter is not None
            try:
                assert adapter._gateway._router is not None
                router = adapter._gateway._router.router_for(TierLevel.CLOUD_FREE.name)
                assert router is not None
                by_id = {p.profile_id: p for p in router.profiles}
                assert by_id["gemini-t2-flash"].priority == -1
                assert by_id["gemini-t2-lite"].priority == 10

                # PlaywrightVisualAuditAdapter uses adapter.chat_vision with default vision_fn
                worktree = tmp_path / "wt"
                worktree.mkdir()
                shot = tmp_path / "cap.png"
                shot.write_bytes(_TINY_PNG)

                def _capture(_u: str, _r: Any, _v: Any, _d: Path) -> list[VisualViewportCapture]:
                    return [VisualViewportCapture("/", (1280, 720), shot)]

                called: dict[str, Any] = {}

                def _fake_chat_vision(
                    sys_p: str, usr_p: str, paths: list[Path]
                ) -> Any:
                    called["sys"] = sys_p
                    called["usr"] = usr_p
                    called["paths"] = paths
                    from agentdev.infrastructure.llm import VisionInvocationResult

                    return VisionInvocationResult(
                        ok=True,
                        text='{"verified_ok": ["via chat_vision"]}',
                        model="gemini-3.8-flash",
                    )

                monkeypatch.setattr(adapter, "chat_vision", _fake_chat_vision)
                auditor = PlaywrightVisualAuditAdapter(capture_fn=_capture)
                outcome = auditor.run_audit(
                    worktree,
                    runtime_env=ProjectRuntimeEnv(health_url="http://127.0.0.1:8501"),
                    artifacts_dir=tmp_path / "arts",
                    llm=adapter,
                )
                assert outcome.ok is True
                assert called.get("paths") == [shot]

                # Local LlamaServerClient without chat_vision still falls back to invoke_vision_chat
                plain_llm = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="local-vl")
                assert getattr(plain_llm, "chat_vision", None) is None
            finally:
                adapter.close()
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()


def test_accurate_gate_names_for_factory_strategies(tmp_path: Path) -> None:
    expected = (
        "visual_audit",
        "qa_verify",
        "arch_plan",
        "pr_council",
        "env_discover",
        "env_up",
        "env_down",
    )
    for strat in expected:
        assert gate_name_for_strategy(strat) == strat
    assert gate_name_for_strategy("unknown_other") == "ruff"

    engine = init_database(tmp_path / "gates.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectORM(slug="p", name="P", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="full-ui-to-pr")
            session.add(goal)
            session.flush()
            task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", state=TaskState.READY.value,
            )
            session.add(task)
            session.flush()

            att = record_attempt_and_telemetry(
                session,
                project_id=proj.id,
                task=task,
                attempt_no=1,
                tier=2,
                strategy="visual_audit",
                outcome=ToolchainOutcome(ok=True, detail="ok"),
                duration_ms=50,
                reflection_decision="NONE",
                diff_unified=None,
                diff_lines=0,
            )
            session.commit()
            gate = session.query(GateRunORM).filter_by(attempt_id=att.id).one()
            assert gate.gate_name == "visual_audit"
    finally:
        engine.dispose()
