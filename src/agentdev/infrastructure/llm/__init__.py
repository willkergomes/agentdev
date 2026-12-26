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
from .safety import (
    CloudSanitizationResult,
    CodeAndEnvRedactor,
    build_code_input_guard,
    sanitize_for_cloud,
)

__all__ = [
    "CloudSanitizationResult",
    "CodeAndEnvRedactor",
    "DEFAULT_LLAMA_BASE_URL",
    "DEFAULT_UNATTENDED_MAX_TOKENS",
    "DEFAULT_UNATTENDED_TIMEOUT_SECONDS",
    "GatewayCallResult",
    "LlamaServerClient",
    "LlmInvocationResult",
    "ServerLiveTelemetry",
    "ServerProps",
    "SlotTelemetry",
    "TierProfileConfig",
    "TieredModelGateway",
    "build_code_input_guard",
    "sanitize_for_cloud",
    "strip_thinking_and_fences",
    "strip_thinking_and_outer_fences",
]
