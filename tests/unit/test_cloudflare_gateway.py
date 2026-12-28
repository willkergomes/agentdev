"""Unit tests for Wave 21: Cloudflare AI Gateway routing, anti-SSRF guard & 6 LLM presets."""

from __future__ import annotations

import urllib.request
from pathlib import Path
from typing import Any

import httpx
import pytest
from agentkit.budget import SamplingParams

from agentdev.cli.main import main
from agentdev.domain.llm_stacks import (
    BUILTIN_LLM_PRESETS,
    LlmProfileSpec,
    get_llm_preset,
    list_llm_preset_names,
)
from agentdev.domain.models import TierLevel
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import (
    CF_GATEWAY_COMPAT_SCHEME,
    CF_GATEWAY_HOST,
    CloudflareGatewayConfig,
    GatewayLlmAdapter,
    build_gateway_for_tier,
    build_tier_profile_configs,
    cf_gateway_headers_for_url,
    invoke_vision_chat,
    make_cf_gateway_opener,
    resolve_cloudflare_gateway_config,
    resolve_effective_base_url,
)

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_cloudflare_gateway_config_validation_and_disable() -> None:
    assert resolve_cloudflare_gateway_config(env={}) is None
    assert (
        resolve_cloudflare_gateway_config(env={"CF_AI_GATEWAY_ACCOUNT_ID": "acct_1"})
        is None
    )

    for disabled_val in ("1", "true", "TRUE", "yes", "on"):
        assert (
            resolve_cloudflare_gateway_config(
                env={
                    "CF_AI_GATEWAY_ACCOUNT_ID": "acct_1",
                    "CF_AI_GATEWAY_NAME": "gw-main",
                    "CF_AI_GATEWAY_TOKEN": "tok-123",
                    "AGENTDEV_CF_AI_GATEWAY_PROXY": "1",
                    "AGENTDEV_CF_AI_GATEWAY_DISABLED": disabled_val,
                }
            )
            is None
        )

    cfg = resolve_cloudflare_gateway_config(
        env={
            "CF_AI_GATEWAY_ACCOUNT_ID": "acct_01-ABC",
            "CF_AI_GATEWAY_NAME": "dev_gw-1",
            "CF_AI_GATEWAY_TOKEN": "secret-tok",
        }
    )
    assert cfg == CloudflareGatewayConfig(
        account_id="acct_01-ABC",
        gateway_name="dev_gw-1",
        token="secret-tok",
        transparent_proxy=False,
    )

    for proxy_val in ("1", "true", "yes", "ON"):
        proxy_cfg = resolve_cloudflare_gateway_config(
            env={
                "CF_AI_GATEWAY_ACCOUNT_ID": "acct_01-ABC",
                "CF_AI_GATEWAY_NAME": "dev_gw-1",
                "CF_AI_GATEWAY_TOKEN": "secret-tok",
                "AGENTDEV_CF_AI_GATEWAY_PROXY": proxy_val,
            }
        )
        assert proxy_cfg is not None
        assert proxy_cfg.transparent_proxy is True

    with pytest.raises(ValueError, match="CF_AI_GATEWAY_ACCOUNT_ID"):
        resolve_cloudflare_gateway_config(
            env={"CF_AI_GATEWAY_ACCOUNT_ID": "bad/slash", "CF_AI_GATEWAY_NAME": "gw"}
        )
    with pytest.raises(ValueError, match="CF_AI_GATEWAY_NAME"):
        resolve_cloudflare_gateway_config(
            env={"CF_AI_GATEWAY_ACCOUNT_ID": "acct", "CF_AI_GATEWAY_NAME": "a" * 65}
        )


def test_resolve_effective_base_url_matrix() -> None:
    direct_cfg = CloudflareGatewayConfig(account_id="acct1", gateway_name="gw1", token="tok")
    proxy_cfg = CloudflareGatewayConfig(
        account_id="acct1", gateway_name="gw1", token="tok", transparent_proxy=True
    )
    prefix = f"https://{CF_GATEWAY_HOST}/v1/acct1/gw1"

    llama = LlmProfileSpec("l1", TierLevel.LOCAL, "llama_server", "qwen", "http://127.0.0.1:8080/v1")
    assert resolve_effective_base_url(llama, direct_cfg) == ("http://127.0.0.1:8080/v1", False)
    assert resolve_effective_base_url(llama, proxy_cfg) == ("http://127.0.0.1:8080/v1", False)
    assert resolve_effective_base_url(llama, None) == ("http://127.0.0.1:8080/v1", False)

    gem = LlmProfileSpec("g1", TierLevel.CLOUD_FREE, "gemini", "gemini-3.5-flash-lite", "")
    # Direct-first default when transparent_proxy=False
    assert resolve_effective_base_url(gem, direct_cfg) == (
        "https://generativelanguage.googleapis.com/v1beta",
        False,
    )
    assert resolve_effective_base_url(gem, direct_cfg, for_vision=True) == (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        False,
    )
    # Opt-in transparent proxy rewriting when transparent_proxy=True
    assert resolve_effective_base_url(gem, proxy_cfg) == (
        f"{prefix}/google-ai-studio/v1beta",
        True,
    )
    assert resolve_effective_base_url(gem, proxy_cfg, for_vision=True) == (
        f"{prefix}/google-ai-studio/v1beta/openai",
        True,
    )
    assert resolve_effective_base_url(gem, None, for_vision=True) == (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        False,
    )

    groq = LlmProfileSpec(
        "gr", TierLevel.CLOUD_FREE, "openai_compat", "llama-3.3-70b", "https://api.groq.com/openai/v1"
    )
    assert resolve_effective_base_url(groq, direct_cfg) == ("https://api.groq.com/openai/v1", False)
    assert resolve_effective_base_url(groq, proxy_cfg) == (f"{prefix}/groq", True)
    assert resolve_effective_base_url(groq, None) == ("https://api.groq.com/openai/v1", False)

    or_spec = LlmProfileSpec(
        "or", TierLevel.CLOUD_FREE, "openai_compat", "qwen:free", "https://openrouter.ai/api/v1"
    )
    assert resolve_effective_base_url(or_spec, direct_cfg) == (
        "https://openrouter.ai/api/v1",
        False,
    )
    assert resolve_effective_base_url(or_spec, proxy_cfg) == (f"{prefix}/openrouter/v1", True)

    oai = LlmProfileSpec(
        "oa", TierLevel.FRONTIER, "openai_compat", "gpt-4.1", "https://api.openai.com/v1"
    )
    assert resolve_effective_base_url(oai, direct_cfg) == ("https://api.openai.com/v1", False)
    assert resolve_effective_base_url(oai, proxy_cfg) == (f"{prefix}/openai", True)

    compat = LlmProfileSpec(
        "cf", TierLevel.CLOUD_FREE, "openai_compat", "groq/llama-3.3-70b", CF_GATEWAY_COMPAT_SCHEME
    )
    assert resolve_effective_base_url(compat, direct_cfg) == (f"{prefix}/compat", True)
    assert resolve_effective_base_url(compat, proxy_cfg) == (f"{prefix}/compat", True)
    with pytest.raises(ValueError, match="CF_AI_GATEWAY_ACCOUNT_ID"):
        resolve_effective_base_url(compat, None)

    already_cf = LlmProfileSpec(
        "cf2", TierLevel.CLOUD_FREE, "openai_compat", "m", f"{prefix}/custom"
    )
    assert resolve_effective_base_url(already_cf, None) == (f"{prefix}/custom", True)
    assert resolve_effective_base_url(already_cf, direct_cfg) == (f"{prefix}/custom", True)

    custom = LlmProfileSpec(
        "cu", TierLevel.CLOUD_FREE, "openai_compat", "m", "https://my-vllm.internal/v1"
    )
    assert resolve_effective_base_url(custom, proxy_cfg) == ("https://my-vllm.internal/v1", False)


def test_anti_ssrf_opener_and_headers() -> None:
    cfg = CloudflareGatewayConfig(account_id="acct1", gateway_name="gw1", token="cf-secret-token")
    assert cf_gateway_headers_for_url(f"https://{CF_GATEWAY_HOST}/v1/a/b/compat", cfg) == {
        "cf-aig-authorization": "Bearer cf-secret-token"
    }
    assert cf_gateway_headers_for_url("https://api.openai.com/v1", cfg) == {}
    assert cf_gateway_headers_for_url(f"https://{CF_GATEWAY_HOST}.evil.com/v1", cfg) == {}
    assert cf_gateway_headers_for_url(f"https://{CF_GATEWAY_HOST}/v1", None) == {}

    seen: list[str | None] = []

    def _fake_transport(req: urllib.request.Request, **kwargs: Any) -> str:
        seen.append(req.get_header("Cf-aig-authorization"))
        return "ok"

    opener = make_cf_gateway_opener("cf-secret-token", transport=_fake_transport)
    opener(urllib.request.Request(f"https://{CF_GATEWAY_HOST}/v1/acct1/gw1/compat"))
    opener(urllib.request.Request("https://api.openai.com/v1/chat/completions"))
    opener(urllib.request.Request(f"https://{CF_GATEWAY_HOST}.attacker.tld/v1"))
    assert seen == ["Bearer cf-secret-token", None, None]


def test_provider_factory_and_vision_extra_headers(tmp_path: Path) -> None:
    LlmProfileCache.invalidate()
    compat_specs = get_llm_preset("cloudflare-unified-compat")

    # Without CF env vars, cf-gateway://compat entries are skipped (only local-llama remains)
    cfgs_no_cf = build_tier_profile_configs(compat_specs, env={"CF_AI_GATEWAY_TOKEN": "tok"})
    assert [c.profile.profile_id for c in cfgs_no_cf] == ["local-llama"]

    env_cf = {
        "CF_AI_GATEWAY_ACCOUNT_ID": "acct1",
        "CF_AI_GATEWAY_NAME": "gw1",
        "CF_AI_GATEWAY_TOKEN": "cf-tok",
    }
    cfgs_cf = build_tier_profile_configs(compat_specs, env=env_cf)
    assert len(cfgs_cf) == 5
    by_id = {c.profile.profile_id: c for c in cfgs_cf}
    assert (
        by_id["cf-compat-gemini-lite"].provider._base_url  # type: ignore[attr-defined]
        == f"https://{CF_GATEWAY_HOST}/v1/acct1/gw1/compat"
    )

    engine = init_database(tmp_path / "cf.db")
    try:
        with create_session_factory(engine)() as session:
            LlmProfileRepository(session).apply_preset("cloudflare-free-cascade")
            session.commit()
            # Default direct-first: standard gemini hits Google directly even with CF creds set
            gw_direct = build_gateway_for_tier(
                session,
                TierLevel.CLOUD_FREE,
                ledger_path=tmp_path / "ledger_direct.db",
                env={**env_cf, "GEMINI_API_KEY": "gem-k"},
            )
            assert isinstance(gw_direct, GatewayLlmAdapter)
            assert gw_direct._vision_base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
            assert gw_direct._vision_extra_headers == {}
            gw_direct.close()

            # Opt-in transparent proxy via AGENTDEV_CF_AI_GATEWAY_PROXY=1
            gw = build_gateway_for_tier(
                session,
                TierLevel.CLOUD_FREE,
                ledger_path=tmp_path / "ledger.db",
                env={**env_cf, "AGENTDEV_CF_AI_GATEWAY_PROXY": "1", "GEMINI_API_KEY": "gem-k"},
            )
            assert isinstance(gw, GatewayLlmAdapter)
            assert gw._vision_base_url == f"https://{CF_GATEWAY_HOST}/v1/acct1/gw1/google-ai-studio/v1beta/openai"
            assert gw._vision_extra_headers == {"cf-aig-authorization": "Bearer cf-tok"}
            cloned = gw.with_sampling(SamplingParams(temperature=0.4, seed=9))
            assert cloned._vision_extra_headers == {"cf-aig-authorization": "Bearer cf-tok"}
            cloned.close()
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()

    # invoke_vision_chat forwards extra_headers while protecting Content-Type and Authorization
    shot = tmp_path / "shot.png"
    shot.write_bytes(_TINY_PNG)
    captured_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        res = invoke_vision_chat(
            base_url=f"https://{CF_GATEWAY_HOST}/v1/acct1/gw1/compat",
            model="google-ai-studio/gemini-3.8-flash",
            system_prompt="Audit UI",
            user_prompt="Check layout",
            image_paths=[shot],
            api_key="my-api-key",
            extra_headers={
                "cf-aig-authorization": "Bearer cf-tok",
                "Authorization": "Bearer spoofed",
                "Content-Type": "text/plain",
            },
            http_client=client,
        )
    assert res.ok is True
    assert captured_headers["cf-aig-authorization"] == "Bearer cf-tok"
    assert captured_headers["authorization"] == "Bearer my-api-key"
    assert captured_headers["content-type"] == "application/json"


def test_all_six_builtin_presets_and_cli_ui_observability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    expected = {
        "gemini-efficiency",
        "hybrid-gemini-openrouter",
        "openai-compat-stack",
        "cloudflare-free-cascade",
        "cloudflare-unified-compat",
        "local-vision-hybrid",
        "local-qwen35-4b",
    }
    assert set(list_llm_preset_names()) == expected
    assert len(BUILTIN_LLM_PRESETS) == 7

    compat = get_llm_preset("cloudflare-unified-compat")
    assert [p.profile_id for p in compat] == [
        "local-llama",
        "cf-compat-gemini-lite",
        "cf-compat-gemini-flash",
        "cf-compat-groq-fast",
        "cf-compat-gemini-pro",
    ]
    assert all(p.base_url == CF_GATEWAY_COMPAT_SCHEME for p in compat[1:])
    assert any(p.requires_vision for p in compat)

    lvh = get_llm_preset("local-vision-hybrid")
    vlm = next(p for p in lvh if p.profile_id == "local-vlm")
    assert vlm.requires_vision is True and vlm.vram_estimate_mb == 4800

    # CLI & UI status check
    LlmProfileCache.invalidate()
    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    assert main(["llm", "apply-preset", "cloudflare-free-cascade", "--home", str(home)]) == 0
    capsys.readouterr()

    monkeypatch.setenv("CF_AI_GATEWAY_ACCOUNT_ID", "acct_demo")
    monkeypatch.setenv("CF_AI_GATEWAY_NAME", "gw_demo")
    monkeypatch.setenv("CF_AI_GATEWAY_TOKEN", "secret_val_never_printed")
    monkeypatch.delenv("AGENTDEV_CF_AI_GATEWAY_PROXY", raising=False)

    assert main(["llm", "list", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert (
        "Cloudflare AI Gateway: ACTIVE (acct_demo/gw_demo | Auth: SET "
        "| mode=DIRECT_FIRST (compat-ready))" in out
    )
    assert "secret_val_never_printed" not in out

    from agentdev.ui.tabs_llm import render_llm_profiles_tab
    from tests.unit.test_llm_cli import _FakeSt

    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        st = _FakeSt()
        render_llm_profiles_tab(st, factory)
        assert any(
            "ACTIVE" in m
            and "acct_demo/gw_demo" in m
            and "mode=DIRECT_FIRST (compat-ready)" in m
            for m in st.messages
        )
        rows = st.dataframes[0]
        by_id = {r["profile_id"]: r for r in rows}
        assert by_id["local-llama"]["routing"] == "Local"
        assert by_id["gemini-t2-lite"]["routing"] == "Direct"
        assert "secret_val_never_printed" not in str(st.messages)

        # Opt-in transparent proxy mode flips CLI, UI banner, and routing label
        monkeypatch.setenv("AGENTDEV_CF_AI_GATEWAY_PROXY", "1")
        assert main(["llm", "list", "--home", str(home)]) == 0
        proxy_out = capsys.readouterr().out
        assert (
            "Cloudflare AI Gateway: ACTIVE (acct_demo/gw_demo | Auth: SET | mode=PROXY)"
            in proxy_out
        )

        st_proxy = _FakeSt()
        render_llm_profiles_tab(st_proxy, factory)
        assert any("ACTIVE" in m and "mode=PROXY" in m for m in st_proxy.messages)
        by_id_proxy = {r["profile_id"]: r for r in st_proxy.dataframes[0]}
        assert by_id_proxy["gemini-t2-lite"]["routing"] == "CF Gateway"
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()
