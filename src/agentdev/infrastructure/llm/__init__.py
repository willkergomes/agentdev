"""Unattended local LLM client adapters."""

from __future__ import annotations

from .llama_server import (
    DEFAULT_LLAMA_BASE_URL,
    DEFAULT_UNATTENDED_MAX_TOKENS,
    DEFAULT_UNATTENDED_TIMEOUT_SECONDS,
    LlamaServerClient,
    LlmInvocationResult,
    strip_thinking_and_fences,
    strip_thinking_and_outer_fences,
)

__all__ = [
    "DEFAULT_LLAMA_BASE_URL",
    "DEFAULT_UNATTENDED_MAX_TOKENS",
    "DEFAULT_UNATTENDED_TIMEOUT_SECONDS",
    "LlamaServerClient",
    "LlmInvocationResult",
    "strip_thinking_and_fences",
    "strip_thinking_and_outer_fences",
]
