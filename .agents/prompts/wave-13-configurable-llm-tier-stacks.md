# Wave 13 — Configurable Per-Tier LLM Stacks & Escalation Policy UI (`v0.13.0`)

## Block 1 — Goal & Scope
Enable UI/CLI management of per-project `max_tier_allowed` and configurable per-tier LLM provider stacks stored in SQLite (`llm_profiles`, storing `api_key_env` names only — never raw secrets) with a versioned RAM cache and `agentkit` REST providers.

## Block 2 — Deliverables
- Per-project escalation policy (`2cb3a7b`): `ProjectRepository.update_max_tier()`, CLI `agentdev project set-tier <slug> <0|1|2|3>`, and `Project Escalation Policy (max_tier_allowed)` card in `ui/tabs_projects.py`.
- Wave 1 (`16e3f84`): `domain/llm_stacks.py` (presets `gemini-efficiency` with `gemini-3.5-flash-lite` -> `gemini-3.8-flash` -> `gemini-3.1-pro-preview`, `hybrid-gemini-openrouter`, `openai-compat-stack`), Alembic `0005_llm_profiles`, `repositories_llm.py` (`LlmProfileRepository` + `LlmProfileCache` invalidated by `(COUNT(*), MAX(updated_at))`), `provider_factory.py` (`GeminiRESTProvider`, `OpenAICompatibleRESTProvider`, `GatewayLlmAdapter`, `build_gateway_for_tier`), and unit tests.
- Wave 2 (`d2f6480`): `src/agentdev/cli/commands_llm.py` (`presets`, `apply-preset`, `list`, `add`, `remove`, `check`), `src/agentdev/ui/tabs_llm.py` (`Logs & FinOps -> LLM Tiers & Providers`), `tests/unit/test_llm_cli.py`, version bump to `0.13.0`, and sequentially reorganized `docs/ROADMAP.md`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commits: `2cb3a7b`, `16e3f84`, `d2f6480` (no `git push`).
