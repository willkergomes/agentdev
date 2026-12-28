# Wave 32.1 (`v0.32.1`) — Direct-First Provider Routing & Opt-In Cloudflare AI Gateway Transparent Proxy

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Invariants: `src/agentdev/domain/` pure Python; every `.py` in `src/agentdev/` `<= 450` lines; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- Save this prompt to `.agents/prompts/wave-32.1-direct-first-cf-gateway-opt-in.md` inside the atomic commit.

## Block 2: Exact Scope
1. **`src/agentdev/infrastructure/llm/cloudflare_gateway.py`:**
   - Add `transparent_proxy: bool = False` to `CloudflareGatewayConfig`.
   - In `resolve_cloudflare_gateway_config(env)`: set `transparent_proxy = source.get("AGENTDEV_CF_AI_GATEWAY_PROXY", "").strip().lower() in _TRUTHY_VALUES` (keep `AGENTDEV_CF_AI_GATEWAY_DISABLED` returning `None`).
   - In `resolve_effective_base_url(spec, cf_cfg, *, for_vision=False)`:
     - Explicit `cf-gateway://compat` and explicit `https://gateway.ai.cloudflare.com/...` URLs continue routing via Cloudflare whenever `cf_cfg` is configured (or URL is already CF Gateway).
     - Transparent proxy rewriting for standard `gemini` (`generativelanguage.googleapis.com`) and `openai_compat` (`api.groq.com`, `openrouter.ai`, `api.openai.com`) ONLY triggers when `cf_cfg is not None and cf_cfg.transparent_proxy` is `True`.
     - Otherwise, `provider="gemini"` with `GEMINI_API_KEY` calls `GeminiRESTProvider` directly against `https://generativelanguage.googleapis.com/v1beta` (`via_cf=False`).
2. **Observability (`doctor.py`, `commands_llm.py`, `tabs_llm.py` — keep tiny, `<= 450` lines):**
   - Show `mode=PROXY` when `cf_cfg.transparent_proxy` else `mode=DIRECT_FIRST (compat-ready)` in `agentdev llm doctor`, `agentdev llm list`, and the UI status banner.
3. **Tests (`tests/unit/test_cloudflare_gateway.py` and any affected doctor/provider_factory tests):**
   - Default `CloudflareGatewayConfig` (`transparent_proxy=False`) routes standard `gemini`/`groq`/`openrouter`/`openai` directly (`via_cf=False`), while `cf-gateway://compat` and explicit CF URLs still route via Cloudflare (`via_cf=True`).
   - `AGENTDEV_CF_AI_GATEWAY_PROXY=1` enables transparent proxy rewriting (`via_cf=True`).
   - `AGENTDEV_CF_AI_GATEWAY_DISABLED=1` still returns `None`.
4. **Version, Docs & Prompt Archive:**
   - Bump `0.32.0` -> `0.32.1` in `pyproject.toml` and `src/agentdev/__init__.py`.
   - Update `specs/021-cloudflare-ai-gateway-and-presets-spec.md`, `docs/USER_GUIDE.md`, and `docs/SYNC_CONTEXT.md` documenting direct-first default and `AGENTDEV_CF_AI_GATEWAY_PROXY=1` opt-in.
   - Save this prompt to `.agents/prompts/wave-32.1-direct-first-cf-gateway-opt-in.md`.

## Block 3: Verification & Atomic Commit
1. Targeted tests during edits: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_cloudflare_gateway.py`.
2. Final single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
3. Create **1 atomic commit** (NO `git push`):
   `fix(llm): make direct provider routing default and Cloudflare transparent proxy opt-in (v0.32.1)`
4. Return: commit SHA, test/coverage counts, modified file list, and any caveats.
