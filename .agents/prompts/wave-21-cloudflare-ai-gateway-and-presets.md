# Wave 21 (`v0.21.0`) — Cloudflare AI Gateway & Expanded LLM Presets

Archived retroactively from commit `4f075a2` (`feat(llm): add Cloudflare AI Gateway routing and expanded LLM presets (v0.21.0)`).

```text
[1. GOAL & SCOPE — Wave 21 (v0.21.0): Cloudflare AI Gateway & Expanded LLM Presets]
Implement `specs/021-cloudflare-ai-gateway-and-presets-spec.md`. Zero DB migrations. Every `.py` under `src/agentdev/` <= 450 lines, `domain/` 100% pure Python, zero secrets in code/DB/logs.

[2. EXACT DELTA]
- NEW `src/agentdev/infrastructure/llm/cloudflare_gateway.py` (<= 160 lines):
  - `CF_GATEWAY_HOST = "gateway.ai.cloudflare.com"`, `CF_GATEWAY_COMPAT_SCHEME = "cf-gateway://compat"`.
  - `CloudflareGatewayConfig(account_id, gateway_name, token="")` (frozen dataclass).
  - `resolve_cloudflare_gateway_config(env)` validating `^[A-Za-z0-9_-]{1,64}$` and respecting `AGENTDEV_CF_AI_GATEWAY_DISABLED`.
  - `resolve_effective_base_url(spec, cf_cfg, *, for_vision=False) -> tuple[str, bool]`: `llama_server` never rewritten; `cf-gateway://compat`; transparent proxy for `gemini` (text/vision), `groq`, `openrouter`, `openai`; custom unknown hosts untouched.
  - `make_cf_gateway_opener(token, transport=None)` and `cf_gateway_headers_for_url(url, cf_cfg)` injecting `cf-aig-authorization: Bearer <token>` ONLY when `urlparse(url).hostname == CF_GATEWAY_HOST`.
- EDIT `src/agentdev/domain/llm_stacks.py`: add `cloudflare-free-cascade`, `cloudflare-unified-compat`, and `local-vision-hybrid` (6 total presets).
- EDIT `src/agentdev/infrastructure/llm/provider_factory.py`: resolve CF Gateway URLs & opener in `build_tier_profile_configs()` / `build_gateway_for_tier()`; skip `cf-gateway://compat` when unconfigured; pass `vision_extra_headers` in `GatewayLlmAdapter` + `with_sampling()`.
- EDIT `src/agentdev/infrastructure/llm/vision_client.py`: add optional `extra_headers` to `invoke_vision_chat()`.
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py`: forward `_vision_extra_headers`.
- EDIT `src/agentdev/ui/tabs_llm.py` and `src/agentdev/cli/commands_llm.py`: Cloudflare AI Gateway status banner/line and `routing` column (`CF Gateway` / `Direct` / `Local`).
- NEW `tests/unit/test_cloudflare_gateway.py` + EDIT `tests/unit/test_config_and_cli.py` (governance check).
- Bump `0.20.0` -> `0.21.0` in `pyproject.toml` and `src/agentdev/__init__.py`; update `specs/021-...md`, `docs/ROADMAP.md`, `docs/USER_GUIDE.md`, `docs/SYNC_CONTEXT.md`.

[3. VERIFICATION GATE & COMMIT]
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_cloudflare_gateway.py tests/unit/test_llm_stacks.py -q`
- Phase 2: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`
- 1 atomic English Conventional Commit (`feat(llm): add Cloudflare AI Gateway routing and expanded LLM presets (v0.21.0)`), NO `git push`.
```
