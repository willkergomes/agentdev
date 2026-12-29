# Wave A (`v0.33.2`) — Upgrade `agentkit>=0.6.0`, Thin `cloudflare_gateway.py` & `extract_json`

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Invariants: `src/agentdev/domain/` pure Python; every `.py` in `src/agentdev/` `<= 450` lines; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- Save this prompt to `.agents/prompts/wave-33.2-agentkit-060-wave-a.md` inside the atomic commit.

## Block 2: Exact Scope
1. **Dependency & Editable Install:**
   - Update `pyproject.toml`: `"agentkit>=0.5.1"` -> `"agentkit>=0.6.0"`, bump version `0.33.1` -> `0.33.2` (and `src/agentdev/__init__.py`).
   - Check `.github/workflows/` for any pinned `@v0.5.1` reference and update to `@v0.6.0`.
   - Run `.\.venv\Scripts\pip.exe install -e D:\Projects\api\agentkit --no-deps; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -c "import agentkit; print(agentkit.__version__); assert agentkit.__version__ == '0.6.0'"`.
2. **Thin Adapter `src/agentdev/infrastructure/llm/cloudflare_gateway.py` (`<= 95` lines):**
   - Import & re-export from `agentkit.budget.providers`: `CF_GATEWAY_COMPAT_SCHEME`, `CF_GATEWAY_HOST`, `CloudflareGatewayConfig`, `cf_gateway_headers_for_url`, `is_cf_gateway_url`, `make_cf_gateway_opener`, `resolve_cf_gateway_url`.
   - Keep `agentdev`-specific logic ONLY:
     - `cf_gateway_mode_label(cf_cfg)`
     - `resolve_cloudflare_gateway_config(env=None)` reading `AGENTDEV_CF_AI_GATEWAY_DISABLED`, `CF_AI_GATEWAY_ACCOUNT_ID`, `CF_AI_GATEWAY_NAME`, `CF_AI_GATEWAY_TOKEN`, `AGENTDEV_CF_AI_GATEWAY_PROXY` and instantiating `agentkit`'s `CloudflareGatewayConfig` (which validates segments in `__post_init__`).
     - `resolve_effective_base_url(spec, cf_cfg, *, for_vision=False)` delegating URL construction to `cf_cfg.compat_url`, `is_cf_gateway_url()`, and `resolve_cf_gateway_url(cf_cfg, slug)` (preserving `transparent_proxy` direct-first default!).
   - Keep `src/agentdev/infrastructure/llm/__init__.py` exports intact.
3. **`src/agentdev/application/council_prompts.py`:**
   - Replace `_JSON_BLOCK_RE` + `json.loads` in `parse_turn_json()` with `agentkit.structured.extract_json(raw_text)` catching `ExtractionError` (checking `isinstance(data, dict)` -> else `fallback`).
   - Remove unused `import json` / `import re` / `_JSON_BLOCK_RE`.
4. **Tests:**
   - Update `tests/unit/test_cloudflare_gateway.py` if any `ValueError` regex match depended on the old custom message wording.
   - Add unit tests in `tests/unit/test_cross_project_council.py` verifying `parse_turn_json()` handles `<think>...</think>` reasoning blocks, fenced JSON, and nested braces inside `proposed_actions`, while falling back cleanly on non-dict/malformed text.
5. **Docs & Prompt Archive:**
   - Update `docs/SYNC_CONTEXT.md` and `specs/021-cloudflare-ai-gateway-and-presets-spec.md` noting delegation to `agentkit v0.6.0`.
   - Save this prompt to `.agents/prompts/wave-33.2-agentkit-060-wave-a.md`.

## Block 3: Verification & Atomic Commit
1. Single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
2. Create **1 atomic commit** (NO `git push`):
   `refactor(llm): upgrade to agentkit 0.6.0, delegate cloudflare gateway and council JSON extraction (v0.33.2)`
3. Return: commit SHA, `agentkit.__version__`, line counts of `cloudflare_gateway.py` / `council_prompts.py`, test/coverage counts, and any caveats.
