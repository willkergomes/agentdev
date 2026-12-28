"""Sanitized cloud LLM client wrapper, retry sampling, and escalation client builders."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from agentkit.budget import RetrySamplingPolicy, SamplingParams
from sqlalchemy.orm import Session

from agentdev.domain.models import TierLevel
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.llm import (
    LlamaServerClient,
    LlmInvocationResult,
    sanitize_for_cloud,
)
from agentdev.infrastructure.llm.provider_factory import build_gateway_for_tier

_DEFAULT_RETRY_POLICY = RetrySamplingPolicy()


class _SanitizedCloudClient(LlamaServerClient):
    """Wraps cloud OpenAI-compat calls with mandatory `sanitize_for_cloud` redaction."""

    def with_sampling(self, params: SamplingParams) -> _SanitizedCloudClient:
        """Return a sanitized clone preserving cloud redaction across retry attempts."""
        return _SanitizedCloudClient(
            base_url=self.base_url,
            model=self.model,
            timeout_seconds=self.timeout_seconds,
            api_key=self._api_key,
            http_client=self._http_client,
            default_temperature=params.temperature,
            default_seed=params.seed,
            cache_prompt=self.cache_prompt,
        )

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 1536,
        timeout_seconds: float | None = None,
        temperature: float | None = None,
        cache_prompt: bool | None = None,
        response_format: Mapping[str, Any] | None = None,
        seed: int | None = None,
        stop: Sequence[str] | None = None,
    ) -> LlmInvocationResult:
        sanitized = sanitize_for_cloud(user_prompt, external_untrusted=False)
        if not sanitized.allowed:
            return LlmInvocationResult(
                ok=False,
                text="",
                model=self.model,
                error=f"Cloud safety gate blocked prompt: {sanitized.rejection_reason}",
            )
        return super().chat(
            system_prompt,
            sanitized.wrapped_text,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            temperature=temperature,
            cache_prompt=cache_prompt,
            response_format=response_format,
            seed=seed,
            stop=stop,
        )


def build_retry_llm_client(client: LlamaServerClient, attempt_no: int) -> LlamaServerClient:
    """Return a sampling-tuned client using `agentkit.budget.RetrySamplingPolicy`."""
    params = _DEFAULT_RETRY_POLICY.for_attempt(attempt_no)
    return client.with_sampling(params)


def build_escalation_llm_client(
    tier: TierLevel,
    default_llm: LlamaServerClient,
    *,
    env: Mapping[str, str] | None = None,
    session: Session | None = None,
    ledger_path: Path | None = None,
) -> LlamaServerClient | None:
    """Return a configured LLM client for `tier`, preferring SQLite `llm_profiles`."""
    if tier <= TierLevel.LOCAL:
        return default_llm

    if session is not None and ledger_path is not None and LlmProfileCache.get_profiles(session):
        adapter = build_gateway_for_tier(
            session,
            tier,
            ledger_path=ledger_path,
            env=env,
        )
        if adapter is not None:
            return adapter

    source = os.environ if env is None else env
    prefix = "AGENTDEV_TIER2" if tier == TierLevel.CLOUD_FREE else "AGENTDEV_TIER3"
    base_url = source.get(f"{prefix}_BASE_URL", "").strip()
    model = source.get(f"{prefix}_MODEL", "").strip()
    if not base_url or not model:
        return None
    api_key = source.get(f"{prefix}_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    client = httpx.Client(headers=headers, timeout=180.0)
    return _SanitizedCloudClient(base_url=base_url, model=model, http_client=client)
