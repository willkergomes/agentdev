# Spec 021 — Cloudflare AI Gateway Routing & Expanded LLM Presets

**Status:** Implemented (`Wave 21`, `v0.21.0`; updated `Wave 32.1`, `v0.32.1`; delegated to `agentkit>=0.6.0` in `Wave A`, `v0.33.2`)

## 1. Purpose & Invariants

Add first-class **Cloudflare AI Gateway** routing (direct-first default with explicit `cf-gateway://compat` BYOK endpoint + opt-in transparent per-provider proxy via `AGENTDEV_CF_AI_GATEWAY_PROXY=1`) matching the proven `sample-web` pattern over `agentkit>=0.6.0`, plus 3 new built-in LLM stack presets (`cloudflare-free-cascade`, `cloudflare-unified-compat`, `local-vision-hybrid`).

- **Zero DB migrations:** All Cloudflare credentials and toggles live exclusively in environment variables (`.env`), never in SQLite (`llm_profiles` remains unchanged).
- **Anti-SSRF token guard:** `cf-aig-authorization: Bearer <token>` is injected **only** when `urlparse(url).hostname == "gateway.ai.cloudflare.com"`.
- **Segment validation:** `CF_AI_GATEWAY_ACCOUNT_ID` and `CF_AI_GATEWAY_NAME` MUST match `^[A-Za-z0-9_-]{1,64}$`.
- **Local isolation:** `llama_server` (`127.0.0.1`, `localhost`, `::1`) and unknown custom hosts are never rewritten through Cloudflare AI Gateway.
- **Pure domain (`ADR-001`):** `src/agentdev/domain/llm_stacks.py` remains 100% pure Python.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines.

## 2. Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `CF_AI_GATEWAY_ACCOUNT_ID` | *(unset)* | Cloudflare Account ID (`^[A-Za-z0-9_-]{1,64}$`). |
| `CF_AI_GATEWAY_NAME` | *(unset)* | Cloudflare AI Gateway slug (`^[A-Za-z0-9_-]{1,64}$`). |
| `CF_AI_GATEWAY_TOKEN` | *(unset)* | Optional token for Authenticated Gateway / BYOK Stored Keys (`cf-aig-authorization`). |
| `AGENTDEV_CF_AI_GATEWAY_PROXY` | `0` | Opt-in (`1`/`true`/`yes`/`on`) to enable transparent proxy URL rewriting for standard `gemini`, `groq`, `openrouter`, and `openai` providers. When unset/false (default), standard providers call upstream APIs directly while `cf-gateway://compat` and explicit `gateway.ai.cloudflare.com` URLs still route via Cloudflare. |
| `AGENTDEV_CF_AI_GATEWAY_DISABLED` | `0` | Set to `1`/`true` to disable Cloudflare AI Gateway completely (`resolve_cloudflare_gateway_config()` returns `None`). |

## 3. Infrastructure Helper (`infrastructure/llm/cloudflare_gateway.py`)

Target size: `<= 95` lines (thin adapter delegating primitives to `agentkit.budget.providers` as of `v0.33.2`).

- Re-exported from `agentkit.budget.providers`:
  - `CF_GATEWAY_HOST = "gateway.ai.cloudflare.com"`
  - `CF_GATEWAY_COMPAT_SCHEME = "cf-gateway://compat"`
  - `CloudflareGatewayConfig(account_id: str, gateway_name: str, token: str = "", transparent_proxy: bool = False)` (frozen dataclass; validates `account_id`/`gateway_name` against `^[A-Za-z0-9_-]{1,64}$` in `__post_init__`, provides `base_prefix` and `compat_url`).
  - `is_cf_gateway_url(url: str) -> bool`
  - `resolve_cf_gateway_url(config: CloudflareGatewayConfig, provider_slug: str) -> str`
  - `make_cf_gateway_opener(token: str, *, transport: Callable[..., Any] | None = None) -> Callable[..., Any]` (adds `cf-aig-authorization: Bearer <token>` **only** if `urlparse(req.full_url).hostname == CF_GATEWAY_HOST` and token is non-empty).
  - `cf_gateway_headers_for_url(url: str, cf_cfg: CloudflareGatewayConfig | None) -> dict[str, str]` (returns `{"cf-aig-authorization": f"Bearer {cf_cfg.token}"}` only when `cf_cfg`, `cf_cfg.token`, and `hostname == CF_GATEWAY_HOST`).
- `cf_gateway_mode_label(cf_cfg: CloudflareGatewayConfig) -> str`: returns `"PROXY"` when `cf_cfg.transparent_proxy` else `"DIRECT_FIRST (compat-ready)"`.
- `resolve_cloudflare_gateway_config(env: Mapping[str, str] | None = None) -> CloudflareGatewayConfig | None`:
  - Returns `None` if `AGENTDEV_CF_AI_GATEWAY_DISABLED` is truthy or either `CF_AI_GATEWAY_ACCOUNT_ID` / `CF_AI_GATEWAY_NAME` is empty.
  - Instantiates `agentkit`'s `CloudflareGatewayConfig`, raising `ValueError` if `account_id` or `gateway_name` fails `^[A-Za-z0-9_-]{1,64}$`.
  - Sets `transparent_proxy = True` only when `AGENTDEV_CF_AI_GATEWAY_PROXY` is truthy (`1`/`true`/`yes`/`on`).
- `resolve_effective_base_url(spec: LlmProfileSpec, cf_cfg: CloudflareGatewayConfig | None, *, for_vision: bool = False) -> tuple[str, bool]`:
  - Returns `(resolved_url, via_cf_gateway)`.
  - `llama_server` is never rewritten (`(spec.base_url or DEFAULT_LLAMA_BASE_URL, False)`).
  - `spec.base_url == "cf-gateway://compat"`:
    - When `cf_cfg` is active (regardless of `transparent_proxy`), returns `(cf_cfg.compat_url, True)`.
    - When `cf_cfg` is `None`, raises `ValueError` (explicitly informing the user that `CF_AI_GATEWAY_ACCOUNT_ID` and `CF_AI_GATEWAY_NAME` are required).
  - Already pointing to `gateway.ai.cloudflare.com` (`is_cf_gateway_url(raw)`) -> returned as-is with `via_cf_gateway=True` (regardless of `transparent_proxy`).
  - Direct-first default (`cf_cfg is None` or `not cf_cfg.transparent_proxy`):
    - `provider == "gemini"` calls `generativelanguage.googleapis.com/v1beta` (or `.../v1beta/openai` for `for_vision=True`) directly (`via_cf_gateway=False`).
    - `provider == "openai_compat"` (`api.groq.com`, `openrouter.ai`, `api.openai.com`, custom hosts) uses `spec.base_url` directly (`via_cf_gateway=False`).
  - Opt-in transparent proxy mapping (`cf_cfg is not None and cf_cfg.transparent_proxy`), delegated to `resolve_cf_gateway_url(cf_cfg, slug)`:
    - `provider == "gemini"` (default base URL or `generativelanguage.googleapis.com`):
      - Text: `gemini` -> `.../google-ai-studio/v1beta`
      - Vision (`for_vision=True`): `gemini_openai` -> `.../google-ai-studio/v1beta/openai`
    - `provider == "openai_compat"` matching known hosts:
      - `api.groq.com` -> `groq` -> `.../groq`
      - `openrouter.ai` -> `openrouter` -> `.../openrouter/v1`
      - `api.openai.com` -> `openai` -> `.../openai`
    - Any other custom host -> returned unchanged with `via_cf_gateway=False`.

## 4. Provider Factory & Vision Client Integration

- `infrastructure/llm/provider_factory.py`:
  - `build_tier_profile_configs()` resolves `cf_cfg = resolve_cloudflare_gateway_config(env)` once, skips profiles whose `resolve_effective_base_url()` fails due to missing `cf_cfg` for `cf-gateway://compat`, passes resolved `base_url` and `opener=make_cf_gateway_opener(cf_cfg.token)` (only when `via_cf_gateway` and `cf_cfg.token`) to `GeminiRESTProvider` and `OpenAICompatibleRESTProvider`.
  - `build_gateway_for_tier()` computes `v_url` with `for_vision=True` and passes `vision_extra_headers=cf_gateway_headers_for_url(v_url, cf_cfg)` into `GatewayLlmAdapter` (and preserves it in `with_sampling()`).
- `infrastructure/llm/vision_client.py`:
  - Adds optional `extra_headers: Mapping[str, str] | None = None` to `invoke_vision_chat()` and merges non-conflicting headers into `headers` (keeping `Content-Type` and `Authorization` intact).

## 5. Expanded Built-In Presets (`domain/llm_stacks.py`)

Keep the 3 existing presets (`gemini-efficiency`, `hybrid-gemini-openrouter`, `openai-compat-stack`) and add 3 new presets (total **6**):

1. **`cloudflare-free-cascade`**: `local-llama` (T1) → `gemini-3.5-flash-lite` (T2, p10) → `gemini-3.8-flash` (T2, p20, `requires_vision=True`) → `groq-t2-fast` (T2, p30) → `openrouter-t2-free` (T2, p40) → `gemini-3.1-pro-preview` (T3, p10).
2. **`cloudflare-unified-compat`**: `local-llama` (T1) → `cf-compat-gemini-lite` (`google-ai-studio/gemini-3.5-flash-lite`, T2, p10) → `cf-compat-gemini-flash` (`google-ai-studio/gemini-3.8-flash`, T2, p20, `requires_vision=True`) → `cf-compat-groq-fast` (`groq/llama-3.3-70b-versatile`, T2, p30) → `cf-compat-gemini-pro` (`google-ai-studio/gemini-3.1-pro-preview`, T3, p10), all cloud entries using `provider="openai_compat"`, `base_url="cf-gateway://compat"`, `api_key_env="CF_AI_GATEWAY_TOKEN"`.
3. **`local-vision-hybrid`**: `local-llama` (T1, p10) + `local-vlm` (T1, p20, `requires_vision=True`, `vram_estimate_mb=4800`) → `gemini-3.8-flash` (T2, p10, `requires_vision=True`) → `gemini-3.1-pro-preview` (T3, p10).

## 6. UI & CLI Observability

- `ui/tabs_llm.py`: compact **Cloudflare AI Gateway** status banner (`ACTIVE: <account>/<gateway> · Auth: SET/OFF · mode=DIRECT_FIRST (compat-ready)` or `mode=PROXY` vs `DIRECT`) and a `routing` column (`CF Gateway` / `Direct` / `Local`) in the profiles dataframe.
- `cli/commands_llm.py` & `infrastructure/llm/doctor.py`: show Cloudflare AI Gateway status line with `mode=PROXY` or `mode=DIRECT_FIRST (compat-ready)` in `agentdev llm list` and `agentdev llm doctor`.

## 7. Verification Gate

- Unit tests in `tests/unit/test_cloudflare_gateway.py`:
  - Segment validation, `AGENTDEV_CF_AI_GATEWAY_DISABLED=1`, and `AGENTDEV_CF_AI_GATEWAY_PROXY=1` opt-in.
  - Direct-first default (`transparent_proxy=False`) routes standard `gemini`/`groq`/`openrouter`/`openai` directly (`via_cf=False`) while keeping `cf-gateway://compat` and explicit `gateway.ai.cloudflare.com` URLs on Cloudflare (`via_cf=True`).
  - Opt-in transparent proxy (`transparent_proxy=True`) rewrites `gemini` text/vision, `groq`, `openrouter`, and `openai` through Cloudflare (`via_cf=True`), while `llama_server` and custom unknown hosts remain untouched.
  - Anti-SSRF opener injects `cf-aig-authorization` only for `gateway.ai.cloudflare.com`.
  - `invoke_vision_chat()` forwards `extra_headers`.
  - All built-in presets present and valid in `BUILTIN_LLM_PRESETS`.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
