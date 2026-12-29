# Wave B (`v0.34.0`) — `agentkit.prompts` in `skills/loader.py` & `PromptCompiler` KV-Cache for `llama-server`

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Invariants: `src/agentdev/domain/` 100% pure Python; **every `.py` in `src/agentdev/` MUST stay `<= 450` lines**; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- Keep `src/agentdev/domain/personas.py` and `src/agentdev/application/persona_advisor.py` untouched.
- Save this prompt to `.agents/prompts/wave-34-agentkit-060-prompts-and-kv-cache.md` inside the atomic commit.

## Block 2: Exact Scope
1. **`src/agentdev/infrastructure/skills/loader.py` (`<= 270` lines):**
   - Delegate standard frontmatter `SKILL.md` parsing to `agentkit.prompts.load_skill_markdown(path, fallback_id=fallback_id)` and map `SkillSpec` + `spec.metadata` -> `agentdev.domain.personas.SkillMetadata` (`recommended_max_tier`, `override_llm_chain`, `max_context_tokens`, `requires_vision`, `min_context_tokens`, `temperature`, `title`, `body_excerpt=spec.instructions[:800]`).
   - Keep a small defensive fallback ONLY when `load_skill_markdown` raises `ValueError` (for legacy/frontmatter-less or bare-CSV `SKILL.md` files).
   - Delegate multi-scope resolution (`project > global > builtin`, `<scope>:<id>` namespacing, shadowing) in `SkillLoader` to `agentkit.prompts.ScopedPromptRegistry` + `InMemoryPromptRegistry` (keeping `discover(..., include_shadowed=...)` and `resolve(ref, project_root=...)` signatures and case-insensitive lookup behavior 100% compatible — normalize registry keys to lowercase!).
   - Update the two residual `override_llm_chain=("local-llama",)` entries in `BUILTIN_SKILLS` (`python-docstrings-fim`, `lint-hygiene`) to `("tier:local",)`.

2. **NEW `src/agentdev/infrastructure/llm/prompt_compiler.py` (`<= 120` lines):**
   - Wrap `agentkit.prompts.PromptCompiler`, `InMemoryPromptRegistry`, `LRUPromptPrefixCache`, `PersonaProfile`, `SkillSpec`, `SkillSelectionRequest`.
   - Expose thread-safe `compile_toolchain_prompt(*, role_id: str, system_preamble: str, user_prompt: str, rules_context: str = "", output_contract: str = "", dynamic_context: str = "", cache: LRUPromptPrefixCache | None = None) -> tuple[str, str, bool]`:
     - Builds Layer 1 (`static_prefix`) from `(role_id, system_preamble, output_contract, rules_context)` cached in a module-level `LRUPromptPrefixCache(max_entries=128)` (plus `clear_prompt_prefix_cache()` for tests).
     - Keeps per-file source code, function snippets, and retry feedback strictly in Layer 2/3 (`dynamic_context` + `user_prompt`), guaranteeing byte-identical `system_prompt` across consecutive functions/files to maximize `llama-server` `cache_prompt: true` -> `timings.cache_n` hits.
     - Returns `(compiled.static_prefix, dynamic_user_prompt, compiled.cache_hit)`.
   - Export `compile_toolchain_prompt` and `clear_prompt_prefix_cache` from `src/agentdev/infrastructure/llm/__init__.py`.

3. **Wire into Toolchains (`python_toolchain.py <= 430` lines):**
   - `src/agentdev/infrastructure/toolchains/python_toolchain.py`: use `compile_toolchain_prompt(...)` at the `docstrings` loop and the `bugfix`/`refactor`/`docs-draft` `llm.chat(...)` call site.
   - `src/agentdev/infrastructure/toolchains/coverage_runner.py`: use `compile_toolchain_prompt(...)` at its `llm.chat(...)` call site.

4. **Tests:**
   - NEW `tests/unit/test_prompt_compiler_and_skills_v060.py`:
     - `parse_skill_markdown` delegates to `agentkit.prompts.load_skill_markdown`, extracts `SkillSpec.metadata` (`recommended_max_tier`, `override_llm_chain`, `requires_vision`, `min_context_tokens`, `temperature`), and falls back cleanly on frontmatter-less `.md`.
     - `SkillLoader` uses `ScopedPromptRegistry` (`project > global > builtin`, `<scope>:<id>`, `include_shadowed=True`).
     - `compile_toolchain_prompt()` returns `cache_hit=False` then `cache_hit=True` with byte-identical `static_prefix` across different `user_prompt` payloads.
     - `PythonToolchainAdapter` (`docstrings` multi-function file) emits identical `system_prompt` across consecutive `llm.chat()` calls.
   - Update any existing test asserting `override_llm_chain == ("local-llama",)` on `BUILTIN_SKILLS` if affected.

5. **Version, Docs & Prompt Archive:**
   - Bump `0.33.2` -> `0.34.0` in `pyproject.toml` and `src/agentdev/__init__.py`.
   - Update `docs/ROADMAP.md` (add **Wave 34 (`v0.34.0`) — `agentkit v0.6.0` Full Adoption & KV-Cache Prompt Compiler *(Completed)***, and bump the planned GitHub Issues wave to **Wave 35 (`v0.35.0`)**).
   - Update `docs/SYNC_CONTEXT.md` and `specs/014-worker-roles-skills-and-cosmic-naming-spec.md`.
   - Save this prompt to `.agents/prompts/wave-34-agentkit-060-prompts-and-kv-cache.md`.

## Block 3: Verification & Atomic Commit
1. Single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
2. Create **1 atomic commit** (NO `git push`):
   `feat(prompts): adopt agentkit.prompts SkillLoader and KV-cache PromptCompiler (v0.34.0)`
3. Return: commit SHA, test/coverage counts, line counts of `skills/loader.py`, `prompt_compiler.py`, `python_toolchain.py`, `coverage_runner.py`, and any caveats.
