"""Unattended local LLM client adapters."""

from __future__ import annotations

from .cloudflare_gateway import (
    CF_GATEWAY_COMPAT_SCHEME,
    CF_GATEWAY_HOST,
    CloudflareGatewayConfig,
    cf_gateway_headers_for_url,
    cf_gateway_mode_label,
    make_cf_gateway_opener,
    resolve_cloudflare_gateway_config,
    resolve_effective_base_url,
)
from .gateway import GatewayCallResult, TieredModelGateway, TierProfileConfig
from .llama_server import (
    DEFAULT_LLAMA_BASE_URL,
    DEFAULT_UNATTENDED_MAX_TOKENS,
    DEFAULT_UNATTENDED_TIMEOUT_SECONDS,
    LlamaServerClient,
    LlmInvocationResult,
    ServerLiveTelemetry,
    ServerProps,
    SlotTelemetry,
    strip_thinking_and_fences,
    strip_thinking_and_outer_fences,
)
from .prompt_compiler import clear_prompt_prefix_cache, compile_toolchain_prompt
from .provider_factory import (
    GatewayLlmAdapter,
    build_gateway_for_tier,
    build_tier_profile_configs,
    resolve_profile_key_status,
)
from .safety import (
    CloudSanitizationResult,
    CodeAndEnvRedactor,
    build_code_input_guard,
    sanitize_for_cloud,
)
from .vision_client import VisionInvocationResult, invoke_vision_chat

__all__ = [
    "CF_GATEWAY_COMPAT_SCHEME",
    "CF_GATEWAY_HOST",
    "CloudSanitizationResult",
    "CloudflareGatewayConfig",
    "CodeAndEnvRedactor",
    "DEFAULT_LLAMA_BASE_URL",
    "DEFAULT_UNATTENDED_MAX_TOKENS",
    "DEFAULT_UNATTENDED_TIMEOUT_SECONDS",
    "GatewayCallResult",
    "GatewayLlmAdapter",
    "LlamaServerClient",
    "LlmInvocationResult",
    "ServerLiveTelemetry",
    "ServerProps",
    "SlotTelemetry",
    "TierProfileConfig",
    "TieredModelGateway",
    "VisionInvocationResult",
    "build_code_input_guard",
    "build_gateway_for_tier",
    "build_tier_profile_configs",
    "cf_gateway_headers_for_url",
    "cf_gateway_mode_label",
    "clear_prompt_prefix_cache",
    "compile_toolchain_prompt",
    "invoke_vision_chat",
    "make_cf_gateway_opener",
    "resolve_cloudflare_gateway_config",
    "resolve_effective_base_url",
    "resolve_profile_key_status",
    "sanitize_for_cloud",
    "strip_thinking_and_fences",
    "strip_thinking_and_outer_fences",
]
