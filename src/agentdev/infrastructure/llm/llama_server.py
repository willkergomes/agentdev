"""Unattended OpenAI-compatible REST client for local `llama-server` / Ollama."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

DEFAULT_LLAMA_BASE_URL = "http://127.0.0.1:8080/v1"
DEFAULT_UNATTENDED_TIMEOUT_SECONDS = 180.0
DEFAULT_UNATTENDED_MAX_TOKENS = 1536

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", flags=re.DOTALL)


def strip_thinking_and_fences(text: str) -> str:
    """Remove `<think>...</think>` blocks and extract code from markdown fences."""
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        return fence_match.group(1).strip()

    lines = cleaned.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def strip_thinking_and_outer_fences(text: str) -> str:
    """Remove `<think>...</think>` blocks and only outer markdown fences."""
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    lines = cleaned.splitlines()
    if len(lines) >= 2 and lines[0].strip().startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    return "\n".join(lines).strip()


@dataclass(frozen=True)
class LlmInvocationResult:
    """Normalized response and telemetry from a local LLM call."""

    ok: bool
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    tokens_per_sec: float | None = None
    latency_ms: int = 0
    error: str | None = None


class LlamaServerClient:
    """HTTP client tuned for unattended local `llama-server` calls (>= 180s timeout)."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_LLAMA_BASE_URL,
        model: str = "local-model",
        timeout_seconds: float = DEFAULT_UNATTENDED_TIMEOUT_SECONDS,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    def _get(self, url: str, timeout: float) -> httpx.Response:
        if self._http_client is not None:
            return self._http_client.get(url, timeout=timeout)
        with httpx.Client(timeout=timeout) as client:
            return client.get(url)

    def _post(self, url: str, payload: dict[str, Any], timeout: float) -> httpx.Response:
        if self._http_client is not None:
            return self._http_client.post(url, json=payload, timeout=timeout)
        with httpx.Client(timeout=timeout) as client:
            return client.post(url, json=payload)

    def check_health(self, *, timeout_seconds: float = 5.0) -> bool:
        """Return True when `{base_url}/models` or `{origin}/health` responds 2xx."""
        try:
            resp = self._get(f"{self.base_url}/models", timeout_seconds)
            if 200 <= resp.status_code < 300:
                return True
        except (httpx.HTTPError, ValueError):
            pass

        parsed = urlsplit(self.base_url)
        health_url = (
            f"{parsed.scheme}://{parsed.netloc}/health"
            if parsed.scheme and parsed.netloc
            else f"{self.base_url}/health"
        )
        try:
            resp = self._get(health_url, timeout_seconds)
            return 200 <= resp.status_code < 300
        except (httpx.HTTPError, ValueError):
            return False

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
        timeout_seconds: float | None = None,
        temperature: float = 0.1,
    ) -> LlmInvocationResult:
        """Send a chat completion request to the local server and capture `tk/s`."""
        eff_timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        t0 = time.monotonic()
        try:
            resp = self._post(f"{self.base_url}/chat/completions", payload, eff_timeout)
            resp.raise_for_status()
            data = resp.json()
            content = str(data["choices"][0]["message"]["content"]).strip()
        except httpx.ConnectError as exc:
            elapsed = int((time.monotonic() - t0) * 1000)
            return LlmInvocationResult(
                ok=False,
                text="",
                model=self.model,
                latency_ms=elapsed,
                error=f"Local LLM unavailable at {self.base_url}: {exc}",
            )
        except httpx.TimeoutException as exc:
            elapsed = int((time.monotonic() - t0) * 1000)
            return LlmInvocationResult(
                ok=False,
                text="",
                model=self.model,
                latency_ms=elapsed,
                error=f"Local LLM timeout after {eff_timeout:.0f}s: {exc}",
            )
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            elapsed = int((time.monotonic() - t0) * 1000)
            return LlmInvocationResult(
                ok=False,
                text="",
                model=self.model,
                latency_ms=elapsed,
                error=f"Local LLM request failed: {exc}",
            )

        latency_ms = int((time.monotonic() - t0) * 1000)
        usage = data.get("usage") if isinstance(data, dict) else {}
        if not isinstance(usage, dict):
            usage = {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)

        tps: float | None = None
        timings = data.get("timings") if isinstance(data, dict) else None
        if isinstance(timings, dict) and timings.get("predicted_per_second") is not None:
            tps = float(timings["predicted_per_second"])
        elif out_tok > 0 and latency_ms > 0:
            tps = round(out_tok / (latency_ms / 1000.0), 2)

        return LlmInvocationResult(
            ok=True,
            text=content,
            model=str(data.get("model") or self.model) if isinstance(data, dict) else self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            tokens_per_sec=tps,
            latency_ms=latency_ms,
        )
