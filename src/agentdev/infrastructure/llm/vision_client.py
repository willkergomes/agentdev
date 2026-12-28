"""Multimodal OpenAI-compatible Vision chat helper with mandatory cloud sanitization."""

from __future__ import annotations

import base64
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .safety import sanitize_for_cloud

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class VisionInvocationResult:
    """Normalized outcome of an OpenAI-compatible multimodal chat completion."""

    ok: bool
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    redactions_count: int = 0
    error: str | None = None


def is_local_vision_url(base_url: str) -> bool:
    """Return True only when `base_url` targets loopback (`127.0.0.1`, `localhost`, `::1`)."""
    return (urlparse(base_url.strip()).hostname or "").strip().lower() in _LOCAL_HOSTS


def invoke_vision_chat(
    *,
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    image_paths: Sequence[Path],
    api_key: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    max_tokens: int = 1536,
    timeout_seconds: float = 180.0,
    temperature: float = 0.2,
    http_client: httpx.Client | None = None,
) -> VisionInvocationResult:
    """Send text + PNG screenshots to `/chat/completions`, sanitizing any non-local call."""
    eff_system, eff_user, redactions = system_prompt, user_prompt, 0
    if not is_local_vision_url(base_url):
        san_sys = sanitize_for_cloud(system_prompt, external_untrusted=False)
        if not san_sys.allowed:
            return VisionInvocationResult(
                False, "", model, redactions_count=san_sys.redactions_count,
                error=san_sys.rejection_reason or "Blocked by cloud safety guard.",
            )
        san_usr = sanitize_for_cloud(user_prompt, external_untrusted=False)
        if not san_usr.allowed:
            return VisionInvocationResult(
                False, "", model,
                redactions_count=san_sys.redactions_count + san_usr.redactions_count,
                error=san_usr.rejection_reason or "Blocked by cloud safety guard.",
            )
        eff_system = san_sys.sanitized_text
        eff_user = san_usr.wrapped_text
        redactions = san_sys.redactions_count + san_usr.redactions_count

    content_parts: list[dict[str, Any]] = [{"type": "text", "text": eff_user}]
    for img_path in image_paths:
        if not img_path.is_file():
            return VisionInvocationResult(
                False, "", model, redactions_count=redactions,
                error=f"Screenshot not found: {img_path}",
            )
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        content_parts.append(
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
        )

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": eff_system},
            {"role": "user", "content": content_parts},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if extra_headers:
        for k, v in extra_headers.items():
            if k.lower() not in {"content-type", "authorization"}:
                headers[k] = v
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    t0 = time.monotonic()
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout_seconds)
    try:
        resp = client.post(endpoint, json=payload, headers=headers, timeout=timeout_seconds)
        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code >= 400:
            err = (
                f"Vision HTTP {resp.status_code} "
                f"(model={model}, url={endpoint}): {resp.text[:250]}"
            )
            return VisionInvocationResult(
                False, "", model, latency_ms=latency_ms, redactions_count=redactions, error=err,
            )
        data = resp.json()
        choices = data.get("choices") or []
        text = str(choices[0]["message"]["content"]) if choices else ""
        usage = data.get("usage") or {}
        return VisionInvocationResult(
            True, text, str(data.get("model") or model),
            int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0),
            latency_ms, redactions,
        )
    except Exception as exc:
        return VisionInvocationResult(
            False, "", model, latency_ms=int((time.monotonic() - t0) * 1000),
            redactions_count=redactions,
            error=f"Vision LLM error (model={model}, url={endpoint}): {exc}",
        )
    finally:
        if owns_client:
            client.close()
