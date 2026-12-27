# Spec 013 — Configurable Per-Tier LLM Stacks & Escalation Policy UI

**Status:** Implemented (`Wave 13`, `v0.13.0`)

## 1. Purpose & Design Invariants

Allow operators to configure per-project escalation ceilings (`max_tier_allowed`) and per-tier LLM provider stacks (local `llama-server`, Gemini, and OpenAI-compatible endpoints) from both CLI and UI without editing code or exposing API keys.

- **Zero secrets in DB, Git, CLI, or UI:** Persist **only `api_key_env`** (environment variable name, e.g., `GEMINI_API_KEY`). Display only `NO_KEY_NEEDED`, `SET`, or `MISSING_KEY`.
- **SQLite as single source of truth:** Store profiles in `llm_profiles` (Alembic `0005_llm_profiles`), never in flat JSON files on disk.
- **Hot-read efficiency:** Serve reads via a thread-safe RAM `LlmProfileCache` invalidated automatically by `(COUNT(*), MAX(updated_at))`.
- **Pure domain:** `src/agentdev/domain/llm_stacks.py` remains 100% pure Python.

## 2. SQLite WAL Schema Extension (Alembic `0005_llm_profiles`)

### `llm_profiles`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `profile_id` | `String(128)` unique | Human-readable profile identifier |
| `tier` | `Integer` | `1` (`LOCAL`), `2` (`CLOUD_FREE`), or `3` (`FRONTIER`) |
| `provider` | `String(32)` | `llama_server`, `gemini`, or `openai_compat` |
| `model` | `String(128)` | Free-text model ID (supports future model families) |
| `base_url` | `String(256)` | Optional base URL override |
| `api_key_env` | `String(128)` | Env var name only (never raw secret) |
| `context_window` | `Integer` | `>= 512` |
| `rpm_limit` / `rpd_limit` | `Integer` | Rate limits (`0` = none) |
| `priority` | `Integer` | Ordering within tier (ascending) |
| `enabled` | `Boolean` | Active flag |
| `updated_at` | `DateTime(tz=True)` | UTC timestamp used in cache token |

## 3. Built-In Presets & Provider Factory

### 3.1 Domain Contracts (`src/agentdev/domain/llm_stacks.py`)
- Immutable `LlmProfileSpec` with validation (`VALID_LLM_PROVIDERS`, `tier in (1, 2, 3)`, `context_window >= 512`, non-negative limits).
- Built-in presets (no deprecated `gemini-2.5` models):
  - `gemini-efficiency` *(default)*: `local-llama` (T1), `gemini-3.5-flash-lite` (T2, prio 10), `gemini-3.8-flash` (T2, prio 20), `gemini-3.1-pro-preview` (T3, prio 10).
  - `hybrid-gemini-openrouter`: adds `qwen/qwen-2.5-coder-32b-instruct:free` (T2, prio 30, `OPENROUTER_API_KEY`).
  - `openai-compat-stack`: `local-llama` (T1), `groq-t2-fast` (T2), `openrouter-t2-free` (T2), `gpt-4.1` (T3).
- Free-text `model` field allows newer/internal IDs (e.g., `gemini-4-*`, `gemini-helium-*`, `gemini-neon-*`, `gemini-carbon-*`, `gemini-hydrogen-*`).

### 3.2 Repository, Cache & Factory (`repositories_llm.py`, `provider_factory.py`)
- `LlmProfileRepository`: `list_all`, `list_by_tier`, `upsert`, `delete`, `apply_preset(replace_existing=...)`, `seed_defaults_if_empty`.
- `LlmProfileCache`: thread-safe RAM cache keyed by DB URL and invalidated automatically by `(COUNT(*), MAX(updated_at))`.
- `provider_factory.py`: maps enabled profiles with present keys into `TierProfileConfig` using `agentkit.budget.providers` (`GeminiRESTProvider`, `OpenAICompatibleRESTProvider`), wrapped in `GatewayLlmAdapter` (`with_sampling` preserved) and built via `build_gateway_for_tier()`.

## 4. CLI & UI Surface

- **Per-project escalation policy:**
  - CLI: `agentdev project set-tier <slug> <0|1|2|3>`
  - UI: `Projects & Queue` -> `Registered Projects` -> `Project Escalation Policy (max_tier_allowed)` card.
- **LLM stack management:**
  - CLI (`src/agentdev/cli/commands_llm.py`): `agentdev llm presets | apply-preset <name> [--keep-existing] | list [--tier {1,2,3}] | add <profile_id> ... | remove <profile_id> | check`.
  - UI (`src/agentdev/ui/tabs_llm.py`, outside `@st.fragment`): `Logs & FinOps` -> `LLM Tiers & Providers` (Quick Stack Preset, profiles table with `key_status`, `Toggle Enabled`, `Delete Profile`, `Add or Update LLM Profile` form, protected by `ui_loading_guard` and `run_with_sqlite_retry`).

## 5. Verification Requirements
- Tests for `LlmProfileSpec`, presets, `LlmProfileRepository`, `LlmProfileCache` invalidation, `provider_factory.py` (`test_llm_profiles_and_factory.py`).
- Tests for all `agentdev llm` subcommands (including zero raw secret leakage) and smoke test for `render_llm_profiles_tab` (`test_llm_cli.py`).
- Tests for `ProjectRepository.update_max_tier()` and `agentdev project set-tier`.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
