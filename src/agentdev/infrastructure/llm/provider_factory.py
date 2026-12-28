"""Factory mapping SQLite `LlmProfileSpec` rows to `agentkit` REST providers and gateways."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from agentkit.budget import AccountProfile, LLMProvider, MediaItem, SamplingParams
from agentkit.budget.providers import (
    DEFAULT_LLAMA_BASE_URL,
    GeminiRESTProvider,
    OpenAICompatibleRESTProvider,
)
from sqlalchemy.orm import Session

from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TierLevel
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache

from .cloudflare_gateway import (
    cf_gateway_headers_for_url,
    make_cf_gateway_opener,
    resolve_cloudflare_gateway_config,
    resolve_effective_base_url,
)
from .gateway import TieredModelGateway, TierProfileConfig
from .llama_server import DEFAULT_UNATTENDED_MAX_TOKENS, LlamaServerClient, LlmInvocationResult
from .vision_client import VisionInvocationResult


def resolve_profile_key_status(
    spec: LlmProfileSpec,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str | None]:
    """Return `(key_present, key_value)` without ever persisting or logging secrets."""
    if spec.provider == "llama_server" or not spec.api_key_env.strip():
        return True, None
    source = os.environ if env is None else env
    val = source.get(spec.api_key_env.strip(), "").strip()
    return (True, val) if val else (False, None)


def build_tier_profile_configs(
    specs: Sequence[LlmProfileSpec],
    *,
    env: Mapping[str, str] | None = None,
) -> list[TierProfileConfig]:
    """Build `TierProfileConfig` entries for enabled profiles whose API keys are present."""
    cf_cfg = resolve_cloudflare_gateway_config(env)
    configs: list[TierProfileConfig] = []
    for spec in specs:
        if not spec.enabled:
            continue
        has_key, api_key = resolve_profile_key_status(spec, env=env)
        if not has_key:
            continue
        try:
            resolved_url, via_cf = resolve_effective_base_url(spec, cf_cfg)
        except ValueError:
            continue

        opener = (
            make_cf_gateway_opener(cf_cfg.token)
            if (via_cf and cf_cfg is not None and cf_cfg.token)
            else None
        )
        tier_label: Literal["free", "paid"] = (
            "paid" if spec.tier == TierLevel.FRONTIER else "free"
        )
        provider: LLMProvider
        if spec.provider == "gemini":
            assert api_key is not None
            provider = GeminiRESTProvider(
                api_key,
                base_url=resolved_url,
                opener=opener,
            )
            account_id = spec.api_key_env or "gemini"
        elif spec.provider == "openai_compat":
            provider = OpenAICompatibleRESTProvider(
                base_url=resolved_url,
                api_key=api_key,
                provider_name=spec.profile_id,
                fallback_on_response_format_error=True,
                opener=opener,
            )
            account_id = spec.api_key_env or spec.profile_id
        else:
            provider = OpenAICompatibleRESTProvider(
                base_url=resolved_url or DEFAULT_LLAMA_BASE_URL,
                api_key=None,
                provider_name="llama_server",
                timeout_sec=180.0,
                fallback_on_response_format_error=True,
            )
            account_id = "local"

        has_vision = bool(
            spec.requires_vision or (spec.local_runtime and spec.local_runtime.mmproj_path)
        )
        profile = AccountProfile(
            profile_id=spec.profile_id, provider=spec.provider, account_id=account_id,
            model=spec.model, tier=tier_label, context_window=spec.context_window,
            priority=spec.priority, rpm=spec.rpm_limit or None,
            rpd=spec.rpd_limit or None, supports_vision=has_vision,
        )
        configs.append(TierProfileConfig(tier=spec.tier, profile=profile, provider=provider))
    return configs


class GatewayLlmAdapter(LlamaServerClient):
    """Drop-in `LlamaServerClient` adapter delegating calls to `TieredModelGateway`."""

    def __init__(
        self,
        gateway: TieredModelGateway,
        *,
        tier: TierLevel,
        model: str,
        default_temperature: float = 0.1,
        default_seed: int | None = None,
        vision_base_url: str | None = None,
        vision_api_key: str | None = None,
        vision_extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            base_url="gateway://agentkit",
            model=model,
            default_temperature=default_temperature,
            default_seed=default_seed,
        )
        self._gateway = gateway
        self._tier = tier
        self._vision_base_url = vision_base_url
        self._vision_api_key = vision_api_key
        self._vision_extra_headers = dict(vision_extra_headers or {})

    @property
    def tier(self) -> TierLevel:
        """Return the target tier isolated inside this adapter."""
        return self._tier

    def with_sampling(self, params: SamplingParams) -> GatewayLlmAdapter:
        """Return a clone sharing the underlying gateway with updated sampling params."""
        return GatewayLlmAdapter(
            self._gateway,
            tier=self._tier,
            model=self.model,
            default_temperature=params.temperature,
            default_seed=params.seed,
            vision_base_url=self._vision_base_url,
            vision_api_key=self._vision_api_key,
            vision_extra_headers=self._vision_extra_headers,
        )

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
        timeout_seconds: float | None = None,
        temperature: float | None = None,
        cache_prompt: bool | None = None,
        response_format: Mapping[str, Any] | None = None,
        seed: int | None = None,
        stop: Sequence[str] | None = None,
    ) -> LlmInvocationResult:
        del timeout_seconds, temperature, cache_prompt, response_format, seed, stop
        res = self._gateway.invoke(
            tier=self._tier,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
        )
        return LlmInvocationResult(
            ok=res.ok, text=res.text, model=res.model or self.model,
            input_tokens=res.input_tokens, output_tokens=res.output_tokens,
            latency_ms=res.latency_ms, error=res.error,
        )

    def chat_vision(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: Sequence[Path],
        *,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
    ) -> VisionInvocationResult:
        """Send text + screenshots through `TieredModelGateway` for quota & failover routing."""
        media_items: list[MediaItem] = []
        for img_path in image_paths:
            if not img_path.is_file():
                return VisionInvocationResult(
                    ok=False, text="", model=self.model, error=f"Screenshot not found: {img_path}"
                )
            data = img_path.read_bytes()
            sfx = img_path.suffix.lower()
            mime = (
                "image/jpeg" if sfx in (".jpg", ".jpeg")
                else "image/webp" if sfx == ".webp" else "image/png"
            )
            media_items.append(
                MediaItem(kind="image", mime_type=mime, size_bytes=len(data), data_bytes=data)
            )
        res = self._gateway.invoke(
            tier=self._tier, system_prompt=system_prompt, user_prompt=user_prompt,
            task_type="vision", max_tokens=max_tokens, media=media_items, requires_vision=True,
        )
        return VisionInvocationResult(
            ok=res.ok, text=res.text, model=res.model or self.model,
            input_tokens=res.input_tokens, output_tokens=res.output_tokens,
            latency_ms=res.latency_ms, redactions_count=res.redactions_count, error=res.error,
        )

    def close(self) -> None:
        """Close the underlying `TieredModelGateway` quota ledger."""
        self._gateway.close()


def build_gateway_for_tier(
    session: Session,
    tier: TierLevel,
    *,
    ledger_path: Path,
    env: Mapping[str, str] | None = None,
    preferred_profile_id: str | None = None,
) -> GatewayLlmAdapter | None:
    """Build a `GatewayLlmAdapter` for `tier` from cached SQLite `llm_profiles`."""
    cf_cfg = resolve_cloudflare_gateway_config(env)
    all_specs = LlmProfileCache.get_profiles(session)
    tier_specs = [s for s in all_specs if s.tier == tier]
    configs = build_tier_profile_configs(tier_specs, env=env)
    if not configs:
        return None
    if preferred_profile_id and preferred_profile_id.strip():
        target = preferred_profile_id.strip().lower()
        configs = [
            replace(c, profile=replace(c.profile, priority=-1))
            if c.profile.profile_id.lower() == target
            else c
            for c in configs
        ]
        configs.sort(key=lambda c: c.profile.profile_id.lower() != target)
    gateway = TieredModelGateway(ledger_path, configs)
    first_id = configs[0].profile.profile_id
    first_spec = next((s for s in tier_specs if s.profile_id == first_id), None)
    v_url: str | None = None
    v_key: str | None = None
    v_headers: dict[str, str] = {}
    if first_spec is not None:
        _, v_key = resolve_profile_key_status(first_spec, env=env)
        v_url, _ = resolve_effective_base_url(first_spec, cf_cfg, for_vision=True)
        v_headers = cf_gateway_headers_for_url(v_url, cf_cfg)
    return GatewayLlmAdapter(
        gateway,
        tier=tier,
        model=configs[0].profile.model,
        vision_base_url=v_url,
        vision_api_key=v_key,
        vision_extra_headers=v_headers,
    )
