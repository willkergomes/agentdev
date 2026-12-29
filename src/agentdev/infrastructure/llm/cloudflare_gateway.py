"""Thin agentdev adapter delegating Cloudflare AI Gateway routing & anti-SSRF to agentkit."""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlparse

from agentkit.budget.providers import (
    CF_GATEWAY_COMPAT_SCHEME,
    CF_GATEWAY_HOST,
    DEFAULT_LLAMA_BASE_URL,
    CloudflareGatewayConfig,
    cf_gateway_headers_for_url,
    is_cf_gateway_url,
    make_cf_gateway_opener,
    resolve_cf_gateway_url,
)
from agentkit.budget.providers.gemini_rest import DEFAULT_GEMINI_BASE_URL
from agentkit.budget.providers.openai_compat_rest import DEFAULT_OPENAI_BASE_URL

from agentdev.domain.llm_stacks import LlmProfileSpec

__all__ = [
    "CF_GATEWAY_COMPAT_SCHEME", "CF_GATEWAY_HOST", "CloudflareGatewayConfig",
    "cf_gateway_headers_for_url", "cf_gateway_mode_label", "is_cf_gateway_url",
    "make_cf_gateway_opener", "resolve_cf_gateway_url",
    "resolve_cloudflare_gateway_config", "resolve_effective_base_url",
]
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_OPENAI_COMPAT_PROVIDER_MAP: dict[str, str] = {
    "api.groq.com": "groq", "openrouter.ai": "openrouter", "api.openai.com": "openai",
}


def cf_gateway_mode_label(cf_cfg: CloudflareGatewayConfig) -> str:
    """Return the human-readable routing mode label (`PROXY` vs `DIRECT_FIRST (compat-ready)`)."""
    return "PROXY" if cf_cfg.transparent_proxy else "DIRECT_FIRST (compat-ready)"


def resolve_cloudflare_gateway_config(
    env: Mapping[str, str] | None = None,
) -> CloudflareGatewayConfig | None:
    """Resolve Cloudflare AI Gateway settings from environment variables."""
    source = os.environ if env is None else env
    if source.get("AGENTDEV_CF_AI_GATEWAY_DISABLED", "").strip().lower() in _TRUTHY_VALUES:
        return None
    account_id = source.get("CF_AI_GATEWAY_ACCOUNT_ID", "").strip()
    gateway_name = source.get("CF_AI_GATEWAY_NAME", "").strip()
    if not account_id or not gateway_name:
        return None
    return CloudflareGatewayConfig(
        account_id=account_id,
        gateway_name=gateway_name,
        token=source.get("CF_AI_GATEWAY_TOKEN", "").strip(),
        transparent_proxy=(
            source.get("AGENTDEV_CF_AI_GATEWAY_PROXY", "").strip().lower() in _TRUTHY_VALUES
        ),
    )


def resolve_effective_base_url(
    spec: LlmProfileSpec, cf_cfg: CloudflareGatewayConfig | None, *, for_vision: bool = False
) -> tuple[str, bool]:
    """Return `(resolved_base_url, via_cf_gateway)` for `spec`."""
    raw = spec.base_url.strip()
    if spec.provider == "llama_server":
        return raw or DEFAULT_LLAMA_BASE_URL, False
    if raw == CF_GATEWAY_COMPAT_SCHEME:
        if cf_cfg is None:
            raise ValueError(
                f"Profile '{spec.profile_id}' uses '{CF_GATEWAY_COMPAT_SCHEME}', which requires "
                "CF_AI_GATEWAY_ACCOUNT_ID and CF_AI_GATEWAY_NAME."
            )
        return cf_cfg.compat_url, True
    if raw and is_cf_gateway_url(raw):
        return raw, True
    if spec.provider == "gemini":
        effective = raw or DEFAULT_GEMINI_BASE_URL
        host = (urlparse(effective).hostname or "").strip().lower()
        is_google = host == "generativelanguage.googleapis.com"
        if cf_cfg is not None and cf_cfg.transparent_proxy and is_google:
            return resolve_cf_gateway_url(cf_cfg, "gemini_openai" if for_vision else "gemini"), True
        if for_vision and is_google:
            return "https://generativelanguage.googleapis.com/v1beta/openai", False
        return effective, False
    effective = raw or DEFAULT_OPENAI_BASE_URL
    host = (urlparse(effective).hostname or "").strip().lower()
    if cf_cfg is not None and cf_cfg.transparent_proxy and host in _OPENAI_COMPAT_PROVIDER_MAP:
        return resolve_cf_gateway_url(cf_cfg, _OPENAI_COMPAT_PROVIDER_MAP[host]), True
    return effective, False
