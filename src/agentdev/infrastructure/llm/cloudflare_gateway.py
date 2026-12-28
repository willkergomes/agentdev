"""Cloudflare AI Gateway routing, segment validation, and anti-SSRF header injection."""

from __future__ import annotations

import os
import re
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from agentkit.budget.providers import DEFAULT_LLAMA_BASE_URL
from agentkit.budget.providers.gemini_rest import DEFAULT_GEMINI_BASE_URL
from agentkit.budget.providers.openai_compat_rest import DEFAULT_OPENAI_BASE_URL

from agentdev.domain.llm_stacks import LlmProfileSpec

CF_GATEWAY_HOST = "gateway.ai.cloudflare.com"
CF_GATEWAY_COMPAT_SCHEME = "cf-gateway://compat"

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_OPENAI_COMPAT_PROVIDER_MAP: dict[str, str] = {
    "api.groq.com": "groq",
    "openrouter.ai": "openrouter/v1",
    "api.openai.com": "openai",
}


@dataclass(frozen=True)
class CloudflareGatewayConfig:
    """Validated Cloudflare AI Gateway target configuration (env-only, never persisted)."""

    account_id: str
    gateway_name: str
    token: str = ""
    transparent_proxy: bool = False

    @property
    def base_prefix(self) -> str:
        """Return the `https://gateway.ai.cloudflare.com/v1/<acct>/<gw>` prefix."""
        return f"https://{CF_GATEWAY_HOST}/v1/{self.account_id}/{self.gateway_name}"


def cf_gateway_mode_label(cf_cfg: CloudflareGatewayConfig) -> str:
    """Return the human-readable routing mode label (`PROXY` vs `DIRECT_FIRST (compat-ready)`)."""
    return "PROXY" if cf_cfg.transparent_proxy else "DIRECT_FIRST (compat-ready)"


def _validate_segment(value: str, env_name: str) -> str:
    if not _SEGMENT_RE.fullmatch(value):
        raise ValueError(
            f"Invalid {env_name}='{value}'. Expected 1..64 chars matching ^[A-Za-z0-9_-]{{1,64}}$."
        )
    return value


def resolve_cloudflare_gateway_config(
    env: Mapping[str, str] | None = None,
) -> CloudflareGatewayConfig | None:
    """Resolve Cloudflare AI Gateway settings from environment variables.

    Returns `None` if disabled via `AGENTDEV_CF_AI_GATEWAY_DISABLED` or when either
    `CF_AI_GATEWAY_ACCOUNT_ID` or `CF_AI_GATEWAY_NAME` is unset/empty.
    """
    source = os.environ if env is None else env
    disabled = source.get("AGENTDEV_CF_AI_GATEWAY_DISABLED", "").strip().lower()
    if disabled in _TRUTHY_VALUES:
        return None

    account_id = source.get("CF_AI_GATEWAY_ACCOUNT_ID", "").strip()
    gateway_name = source.get("CF_AI_GATEWAY_NAME", "").strip()
    if not account_id or not gateway_name:
        return None

    _validate_segment(account_id, "CF_AI_GATEWAY_ACCOUNT_ID")
    _validate_segment(gateway_name, "CF_AI_GATEWAY_NAME")
    token = source.get("CF_AI_GATEWAY_TOKEN", "").strip()
    transparent_proxy = (
        source.get("AGENTDEV_CF_AI_GATEWAY_PROXY", "").strip().lower() in _TRUTHY_VALUES
    )
    return CloudflareGatewayConfig(
        account_id=account_id,
        gateway_name=gateway_name,
        token=token,
        transparent_proxy=transparent_proxy,
    )


def _is_cf_gateway_url(url: str) -> bool:
    return (urlparse(url.strip()).hostname or "").strip().lower() == CF_GATEWAY_HOST


def resolve_effective_base_url(
    spec: LlmProfileSpec,
    cf_cfg: CloudflareGatewayConfig | None,
    *,
    for_vision: bool = False,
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
        return f"{cf_cfg.base_prefix}/compat", True

    if raw and _is_cf_gateway_url(raw):
        return raw, True

    if spec.provider == "gemini":
        effective = raw or DEFAULT_GEMINI_BASE_URL
        host = (urlparse(effective).hostname or "").strip().lower()
        is_google = host == "generativelanguage.googleapis.com"
        if cf_cfg is not None and cf_cfg.transparent_proxy and is_google:
            suffix = "google-ai-studio/v1beta/openai" if for_vision else "google-ai-studio/v1beta"
            return f"{cf_cfg.base_prefix}/{suffix}", True
        if for_vision and is_google:
            return "https://generativelanguage.googleapis.com/v1beta/openai", False
        return effective, False

    effective = raw or DEFAULT_OPENAI_BASE_URL
    host = (urlparse(effective).hostname or "").strip().lower()
    if cf_cfg is not None and cf_cfg.transparent_proxy and host in _OPENAI_COMPAT_PROVIDER_MAP:
        slug = _OPENAI_COMPAT_PROVIDER_MAP[host]
        return f"{cf_cfg.base_prefix}/{slug}", True
    return effective, False


def cf_gateway_headers_for_url(
    url: str,
    cf_cfg: CloudflareGatewayConfig | None,
) -> dict[str, str]:
    """Return `cf-aig-authorization` header ONLY when targeting `gateway.ai.cloudflare.com`."""
    if cf_cfg is None or not cf_cfg.token.strip():
        return {}
    if not _is_cf_gateway_url(url):
        return {}
    return {"cf-aig-authorization": f"Bearer {cf_cfg.token.strip()}"}


def make_cf_gateway_opener(
    token: str,
    *,
    transport: Callable[..., Any] | None = None,
) -> Callable[..., Any]:
    """Return a `urlopen`-compatible opener injecting `cf-aig-authorization` ONLY for CF Gateway."""
    clean_token = token.strip()
    base_transport = transport or urllib.request.urlopen

    def _opener(req: urllib.request.Request, *args: Any, **kwargs: Any) -> Any:
        url = getattr(req, "full_url", None) or (req if isinstance(req, str) else "")
        if clean_token and _is_cf_gateway_url(str(url)) and isinstance(req, urllib.request.Request):
            req.add_unredirected_header("cf-aig-authorization", f"Bearer {clean_token}")
        return base_transport(req, *args, **kwargs)

    return _opener
