"""Unattended local LLM client adapters."""

from __future__ import annotations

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
    "CloudSanitizationResult",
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
    "invoke_vision_chat",
    "resolve_profile_key_status",
    "sanitize_for_cloud",
    "strip_thinking_and_fences",
    "strip_thinking_and_outer_fences",
]
