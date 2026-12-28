"""Pure domain contracts and built-in presets for configurable LLM tier stacks."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .models import TierLevel
from .runtime import LocalRuntimeSpec

VALID_LLM_PROVIDERS: tuple[str, ...] = ("llama_server", "gemini", "openai_compat")
DEFAULT_LLM_PRESET = "gemini-efficiency"


@dataclass(frozen=True)
class LlmProfileSpec:
    """Immutable specification of a single LLM provider profile bound to a tier.

    Security invariant: stores only `api_key_env` (the environment variable name),
    never raw secret values.
    """

    profile_id: str
    tier: TierLevel
    provider: str
    model: str
    base_url: str = ""
    api_key_env: str = ""
    context_window: int = 8_192
    rpm_limit: int = 0
    rpd_limit: int = 0
    priority: int = 10
    enabled: bool = True
    requires_vision: bool = False
    vram_estimate_mb: int = 0
    default_temperature: float = 0.1
    cache_prompt: bool = True
    local_runtime: LocalRuntimeSpec | None = None

    def __post_init__(self) -> None:
        if not self.profile_id.strip():
            raise ValueError("profile_id must be non-empty.")
        if not self.model.strip():
            raise ValueError("model must be non-empty.")
        if self.provider not in VALID_LLM_PROVIDERS:
            valid = ", ".join(VALID_LLM_PROVIDERS)
            raise ValueError(f"Unknown provider '{self.provider}'. Expected one of: {valid}.")
        if int(self.tier) not in (1, 2, 3):
            raise ValueError("tier must be 1 (LOCAL), 2 (CLOUD_FREE), or 3 (FRONTIER).")
        if self.context_window < 512:
            raise ValueError("context_window must be >= 512.")
        if self.rpm_limit < 0 or self.rpd_limit < 0:
            raise ValueError("rpm_limit and rpd_limit must be >= 0.")
        if self.vram_estimate_mb < 0:
            raise ValueError("vram_estimate_mb must be >= 0.")


_LOCAL_LLAMA = LlmProfileSpec(
    profile_id="local-llama",
    tier=TierLevel.LOCAL,
    provider="llama_server",
    model="local-model",
    base_url="http://127.0.0.1:8080/v1",
    context_window=8_192,
    priority=10,
)

_GEMINI_T2_LITE = LlmProfileSpec(
    profile_id="gemini-t2-lite",
    tier=TierLevel.CLOUD_FREE,
    provider="gemini",
    model="gemini-3.5-flash-lite",
    api_key_env="GEMINI_API_KEY",
    context_window=1_000_000,
    rpm_limit=15,
    rpd_limit=1_000,
    priority=10,
    requires_vision=True,
)

_GEMINI_T2_FLASH = LlmProfileSpec(
    profile_id="gemini-t2-flash",
    tier=TierLevel.CLOUD_FREE,
    provider="gemini",
    model="gemini-3.8-flash",
    api_key_env="GEMINI_API_KEY",
    context_window=1_000_000,
    rpm_limit=10,
    rpd_limit=500,
    priority=20,
    requires_vision=True,
)

_GEMINI_T3_PRO = LlmProfileSpec(
    profile_id="gemini-t3-pro",
    tier=TierLevel.FRONTIER,
    provider="gemini",
    model="gemini-3.1-pro-preview",
    api_key_env="GEMINI_API_KEY",
    context_window=1_000_000,
    rpm_limit=5,
    rpd_limit=100,
    priority=10,
    requires_vision=True,
)

_OPENROUTER_T2_FREE = LlmProfileSpec(
    profile_id="openrouter-t2-free",
    tier=TierLevel.CLOUD_FREE,
    provider="openai_compat",
    model="qwen/qwen-2.5-coder-32b-instruct:free",
    base_url="https://openrouter.ai/api/v1",
    api_key_env="OPENROUTER_API_KEY",
    context_window=32_768,
    rpm_limit=20,
    rpd_limit=200,
    priority=30,
)

_GROQ_T2_FAST = LlmProfileSpec(
    profile_id="groq-t2-fast",
    tier=TierLevel.CLOUD_FREE,
    provider="openai_compat",
    model="llama-3.3-70b-versatile",
    base_url="https://api.groq.com/openai/v1",
    api_key_env="GROQ_API_KEY",
    context_window=32_768,
    rpm_limit=30,
    rpd_limit=1_000,
    priority=10,
)

BUILTIN_LLM_PRESETS: dict[str, tuple[LlmProfileSpec, ...]] = {
    "gemini-efficiency": (
        _LOCAL_LLAMA,
        _GEMINI_T2_LITE,
        _GEMINI_T2_FLASH,
        _GEMINI_T3_PRO,
    ),
    "hybrid-gemini-openrouter": (
        _LOCAL_LLAMA,
        _GEMINI_T2_LITE,
        _GEMINI_T2_FLASH,
        _OPENROUTER_T2_FREE,
        _GEMINI_T3_PRO,
    ),
    "openai-compat-stack": (
        _LOCAL_LLAMA,
        _GROQ_T2_FAST,
        LlmProfileSpec(
            profile_id="openrouter-t2-free",
            tier=TierLevel.CLOUD_FREE,
            provider="openai_compat",
            model="qwen/qwen-2.5-coder-32b-instruct:free",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            context_window=32_768,
            rpm_limit=20,
            rpd_limit=200,
            priority=20,
        ),
        LlmProfileSpec(
            profile_id="openai-t3-frontier",
            tier=TierLevel.FRONTIER,
            provider="openai_compat",
            model="gpt-4.1",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            context_window=128_000,
            rpm_limit=10,
            rpd_limit=100,
            priority=10,
        ),
    ),
    "cloudflare-free-cascade": (
        _LOCAL_LLAMA,
        _GEMINI_T2_LITE,
        replace(_GEMINI_T2_FLASH, priority=20, requires_vision=True),
        replace(_GROQ_T2_FAST, priority=30),
        replace(_OPENROUTER_T2_FREE, priority=40),
        _GEMINI_T3_PRO,
    ),
    "cloudflare-unified-compat": (
        _LOCAL_LLAMA,
        LlmProfileSpec(
            profile_id="cf-compat-gemini-lite",
            tier=TierLevel.CLOUD_FREE,
            provider="openai_compat",
            model="google-ai-studio/gemini-3.5-flash-lite",
            base_url="cf-gateway://compat",
            api_key_env="CF_AI_GATEWAY_TOKEN",
            context_window=1_000_000,
            rpm_limit=15,
            rpd_limit=1_000,
            priority=10,
        ),
        LlmProfileSpec(
            profile_id="cf-compat-gemini-flash",
            tier=TierLevel.CLOUD_FREE,
            provider="openai_compat",
            model="google-ai-studio/gemini-3.8-flash",
            base_url="cf-gateway://compat",
            api_key_env="CF_AI_GATEWAY_TOKEN",
            context_window=1_000_000,
            rpm_limit=10,
            rpd_limit=500,
            priority=20,
            requires_vision=True,
        ),
        LlmProfileSpec(
            profile_id="cf-compat-groq-fast",
            tier=TierLevel.CLOUD_FREE,
            provider="openai_compat",
            model="groq/llama-3.3-70b-versatile",
            base_url="cf-gateway://compat",
            api_key_env="CF_AI_GATEWAY_TOKEN",
            context_window=32_768,
            rpm_limit=30,
            rpd_limit=1_000,
            priority=30,
        ),
        LlmProfileSpec(
            profile_id="cf-compat-gemini-pro",
            tier=TierLevel.FRONTIER,
            provider="openai_compat",
            model="google-ai-studio/gemini-3.1-pro-preview",
            base_url="cf-gateway://compat",
            api_key_env="CF_AI_GATEWAY_TOKEN",
            context_window=1_000_000,
            rpm_limit=5,
            rpd_limit=100,
            priority=10,
        ),
    ),
    "local-vision-hybrid": (
        _LOCAL_LLAMA,
        LlmProfileSpec(
            profile_id="local-vlm",
            tier=TierLevel.LOCAL,
            provider="llama_server",
            model="local-vlm",
            base_url="http://127.0.0.1:8080/v1",
            context_window=8_192,
            priority=20,
            requires_vision=True,
            vram_estimate_mb=4_800,
        ),
        replace(_GEMINI_T2_FLASH, priority=10, requires_vision=True),
        _GEMINI_T3_PRO,
    ),
    "local-qwen35-4b": (
        LlmProfileSpec(
            profile_id="local-qwen35-4b",
            tier=TierLevel.LOCAL,
            provider="llama_server",
            model="qwen3.5-4b",
            base_url="http://127.0.0.1:8080/v1",
            context_window=16_384,
            priority=10,
            vram_estimate_mb=4_200,
            local_runtime=LocalRuntimeSpec(
                hf_repo="unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL",
                alias="qwen3.5-4b",
                kv_cache_type_k="q8_0",
                kv_cache_type_v="q8_0",
                flash_attn=True,
                temperature=0.6,
                top_p=0.95,
                top_k=20,
                min_p=0.0,
            ),
        ),
        _GEMINI_T2_LITE,
        _GEMINI_T2_FLASH,
        _GEMINI_T3_PRO,
    ),
}


def list_llm_preset_names() -> tuple[str, ...]:
    """Return all built-in LLM stack preset names in deterministic order."""
    return tuple(BUILTIN_LLM_PRESETS.keys())


def get_llm_preset(name: str) -> tuple[LlmProfileSpec, ...]:
    """Return the immutable profile tuple for preset `name`, raising ValueError if unknown."""
    key = (name or "").strip().lower()
    if key not in BUILTIN_LLM_PRESETS:
        available = ", ".join(list_llm_preset_names())
        raise ValueError(f"Unknown LLM preset '{name}'. Available: {available}.")
    return BUILTIN_LLM_PRESETS[key]
