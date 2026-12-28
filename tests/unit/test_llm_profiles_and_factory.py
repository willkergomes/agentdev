"""Unit & migration tests for configurable SQLite llm_profiles, RAM cache, and Gemini presets."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from agentkit.budget import SamplingParams
from agentkit.budget.providers import GeminiRESTProvider, OpenAICompatibleRESTProvider

from agentdev.application.reflection_runner import (
    _SanitizedCloudClient,
    build_escalation_llm_client,
)
from agentdev.domain import (
    DEFAULT_LLM_PRESET,
    LlmProfileSpec,
    TierLevel,
    get_llm_preset,
    list_llm_preset_names,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import (
    GatewayCallResult,
    GatewayLlmAdapter,
    LlamaServerClient,
    TieredModelGateway,
    build_gateway_for_tier,
    build_tier_profile_configs,
    resolve_profile_key_status,
)


def test_domain_llm_presets_and_validation() -> None:
    names = list_llm_preset_names()
    assert DEFAULT_LLM_PRESET in names
    assert "hybrid-gemini-openrouter" in names
    assert "openai-compat-stack" in names

    gem = get_llm_preset("gemini-efficiency")
    models = {p.model for p in gem}
    assert {"gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.1-pro-preview"} <= models

    with pytest.raises(ValueError, match="Unknown LLM preset"):
        get_llm_preset("does-not-exist")
    with pytest.raises(ValueError, match="Unknown provider"):
        LlmProfileSpec("bad", TierLevel.CLOUD_FREE, "bedrock", "m")
    with pytest.raises(ValueError, match="tier must be 1"):
        LlmProfileSpec("bad", TierLevel.DETERMINISTIC, "gemini", "m")
    with pytest.raises(ValueError, match="context_window"):
        LlmProfileSpec("bad", TierLevel.LOCAL, "llama_server", "m", context_window=100)


def test_alembic_0005_llm_profiles_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_llm.db"
    env = dict(os.environ)
    env["AGENTDEV_HOME"] = str(tmp_path)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{db_file.resolve().as_posix()}"

    for cmd in ("upgrade head", "downgrade -1", "upgrade head"):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *cmd.split()],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {cmd} failed: {proc.stderr}"

    conn = sqlite3.connect(db_file)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(llm_profiles)").fetchall()}
    finally:
        conn.close()
    assert {"profile_id", "tier", "provider", "model", "api_key_env", "enabled"} <= cols


def test_llm_profile_repository_and_ram_cache_invalidation(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            assert len(repo.apply_preset(DEFAULT_LLM_PRESET)) == 4
            assert len(repo.apply_preset(DEFAULT_LLM_PRESET, replace_existing=False)) == 4
            session.commit()

            first = LlmProfileCache.get_profiles(session)
            second = LlmProfileCache.get_profiles(session)
            assert first == second
            assert len(first) == 4

            # Upsert updates updated_at -> cache automatically invalidates
            repo.upsert(
                LlmProfileSpec(
                    profile_id="custom-g4",
                    tier=TierLevel.FRONTIER,
                    provider="gemini",
                    model="gemini-4-neon-custom",
                    api_key_env="GEMINI_API_KEY",
                    context_window=200_000,
                )
            )
            session.commit()
            refreshed = LlmProfileCache.get_profiles(session)
            assert len(refreshed) == 5
            assert any(p.model == "gemini-4-neon-custom" for p in refreshed)

            assert len(repo.list_by_tier(TierLevel.CLOUD_FREE)) == 2
            assert repo.delete("custom-g4") is True
            assert repo.delete("custom-g4") is False
            session.commit()

            after_del = LlmProfileCache.get_profiles(session)
            assert len(after_del) == 4

            applied = repo.apply_preset("hybrid-gemini-openrouter")
            assert len(applied) == 5
            session.commit()
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()


def test_provider_factory_key_status_and_gateway_adapter(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    specs = get_llm_preset("hybrid-gemini-openrouter")
    local_spec = specs[0]
    assert resolve_profile_key_status(local_spec, env={}) == (True, None)
    assert resolve_profile_key_status(specs[1], env={}) == (False, None)
    assert resolve_profile_key_status(specs[1], env={"GEMINI_API_KEY": "k1"}) == (True, "k1")

    configs = build_tier_profile_configs(
        specs,
        env={"GEMINI_API_KEY": "gem-secret", "OPENROUTER_API_KEY": "or-secret"},
    )
    assert len(configs) == 5
    by_id = {c.profile.profile_id: c for c in configs}
    assert isinstance(by_id["gemini-t2-lite"].provider, GeminiRESTProvider)
    assert isinstance(by_id["openrouter-t2-free"].provider, OpenAICompatibleRESTProvider)

    # Disabled profile skipped
    disabled_spec = LlmProfileSpec(
        profile_id="off",
        tier=TierLevel.CLOUD_FREE,
        provider="gemini",
        model="gemini-3.8-flash",
        api_key_env="GEMINI_API_KEY",
        enabled=False,
    )
    assert build_tier_profile_configs([disabled_spec], env={"GEMINI_API_KEY": "k"}) == []

    # GatewayLlmAdapter + with_sampling()
    mock_gw = MagicMock(spec=TieredModelGateway)
    mock_gw.invoke.return_value = GatewayCallResult(
        ok=True,
        tier=TierLevel.CLOUD_FREE,
        profile_id="gemini-t2-lite",
        model="gemini-3.5-flash-lite",
        text="hello",
        input_tokens=12,
        output_tokens=4,
    )
    adapter = GatewayLlmAdapter(mock_gw, tier=TierLevel.CLOUD_FREE, model="gemini-3.5-flash-lite")
    cloned = adapter.with_sampling(SamplingParams(temperature=0.3, seed=77))
    assert isinstance(cloned, GatewayLlmAdapter)
    assert cloned.tier == TierLevel.CLOUD_FREE
    res = cloned.chat("sys", "hi")
    assert res.ok is True and res.text == "hello" and res.input_tokens == 12
    cloned.close()
    mock_gw.close.assert_called_once()

    # build_escalation_llm_client prefers DB profiles, falls back to legacy env vars
    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            LlmProfileRepository(session).apply_preset(DEFAULT_LLM_PRESET)
            session.commit()
            base_llm = LlamaServerClient()

            esc = build_escalation_llm_client(
                TierLevel.CLOUD_FREE,
                base_llm,
                session=session,
                ledger_path=tmp_path / "quota_ledger.db",
                env={"GEMINI_API_KEY": "gem-test"},
            )
            assert isinstance(esc, GatewayLlmAdapter)
            esc.close()

            # Missing GEMINI_API_KEY -> None from DB, falls back to legacy AGENTDEV_TIER2_*
            assert (
                build_gateway_for_tier(
                    session,
                    TierLevel.CLOUD_FREE,
                    ledger_path=tmp_path / "q2.db",
                    env={},
                )
                is None
            )
            legacy = build_escalation_llm_client(
                TierLevel.CLOUD_FREE,
                base_llm,
                session=session,
                ledger_path=tmp_path / "q2.db",
                env={
                    "AGENTDEV_TIER2_BASE_URL": "https://api.example.com/v1",
                    "AGENTDEV_TIER2_MODEL": "legacy-m",
                },
            )
            assert isinstance(legacy, _SanitizedCloudClient)
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()
