"""Thin facade over `agentkit.budget.providers` and `agentkit.structured`."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from agentkit.budget import SamplingParams
from agentkit.budget.providers import (
    DEFAULT_LLAMA_BASE_URL,
    DEFAULT_UNATTENDED_MAX_TOKENS,
    DEFAULT_UNATTENDED_TIMEOUT_SECONDS,
    HttpResponse,
    HttpTransport,
    LlmInvocationResult,
    ServerLiveTelemetry,
    ServerProps,
    SlotTelemetry,
)
from agentkit.budget.providers import (
    LlamaServerClient as _BaseLlamaServerClient,
)
from agentkit.structured import (
    strip_thinking_and_fences,
    strip_thinking_and_outer_fences,
)


class _HttpxTransportAdapter:
    """Adapts `httpx.Client` to `agentkit`'s `HttpTransport` protocol.

    Workaround for `agentkit v0.5.0` where `isinstance(httpx_client, HttpTransport)`
    matches `.request()` even though `httpx.Client.request` expects `json=` instead
    of `json_body=`. Remove once `agentkit v0.5.1` checks the signature upstream.
    """

    def __init__(self, client: Any) -> None:
        self._client = client

    def request(
        self,
        method: str,
        url: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        verb = method.upper()
        req_headers = dict(headers or {})
        if verb == "GET":
            raw_resp = self._client.get(url, headers=req_headers, timeout=timeout)
        elif verb == "POST":
            payload = dict(json_body) if json_body is not None else None
            raw_resp = self._client.post(url, json=payload, headers=req_headers, timeout=timeout)
        else:
            raise ValueError(f"Unsupported HTTP method: {method}")
        raw_content = getattr(raw_resp, "content", None)
        body = (
            bytes(raw_content)
            if isinstance(raw_content, (bytes, bytearray))
            else str(getattr(raw_resp, "text", "")).encode("utf-8")
        )
        raw_hdrs = getattr(raw_resp, "headers", None)
        hdrs = (
            {str(k): str(v) for k, v in raw_hdrs.items()}
            if raw_hdrs is not None and hasattr(raw_hdrs, "items")
            else {}
        )
        return HttpResponse(int(raw_resp.status_code), body, hdrs)


def _adapt_http_client(http_client: Any | None) -> Any | None:
    if http_client is None:
        return None
    if hasattr(http_client, "request"):
        try:
            params = inspect.signature(http_client.request).parameters
            if "json_body" in params:
                return http_client
        except (TypeError, ValueError):
            pass
    if hasattr(http_client, "get") and hasattr(http_client, "post"):
        return _HttpxTransportAdapter(http_client)
    return http_client


class LlamaServerClient(_BaseLlamaServerClient):  # type: ignore[misc]
    """`agentkit` `LlamaServerClient` with safe `httpx.Client` adaptation for v0.5.0."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_LLAMA_BASE_URL,
        model: str = "local-model",
        timeout_seconds: float = DEFAULT_UNATTENDED_TIMEOUT_SECONDS,
        api_key: str | None = None,
        http_client: Any | None = None,
        default_temperature: float = 0.1,
        default_seed: int | None = None,
        cache_prompt: bool = True,
    ) -> None:
        self._raw_http_client = http_client
        super().__init__(
            base_url=base_url,
            model=model,
            timeout_seconds=timeout_seconds,
            api_key=api_key,
            http_client=_adapt_http_client(http_client),
            default_temperature=default_temperature,
            default_seed=default_seed,
            cache_prompt=cache_prompt,
        )

    def with_sampling(self, params: SamplingParams) -> LlamaServerClient:
        """Return a clone with updated sampling params while preserving `httpx` adaptation."""
        return LlamaServerClient(
            base_url=self.base_url,
            model=self.model,
            timeout_seconds=self.timeout_seconds,
            api_key=self._api_key,
            http_client=self._raw_http_client,
            default_temperature=params.temperature,
            default_seed=params.seed,
            cache_prompt=self.cache_prompt,
        )


__all__ = [
    "DEFAULT_LLAMA_BASE_URL",
    "DEFAULT_UNATTENDED_MAX_TOKENS",
    "DEFAULT_UNATTENDED_TIMEOUT_SECONDS",
    "HttpResponse",
    "HttpTransport",
    "LlamaServerClient",
    "LlmInvocationResult",
    "ServerLiveTelemetry",
    "ServerProps",
    "SlotTelemetry",
    "strip_thinking_and_fences",
    "strip_thinking_and_outer_fences",
]
