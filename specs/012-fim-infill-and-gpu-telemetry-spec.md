# Spec 012 — Optional FIM (`/infill`) Docstrings & Live GPU Telemetry

**Status:** Implemented (`Wave 11`, `v0.11.0`)

## 1. Purpose & Design Invariants

Leverage native `llama-server` Fill-In-the-Middle (`/infill`) completion for surgical docstring generation and expose live GPU / slot / KV-cache telemetry in the Streamlit sidebar with zero extra dependencies.

- **Opt-in & fail-safe:** FIM mode is enabled only when `AGENTDEV_USE_FIM=1`. Any failure or unsupported endpoint falls back transparently to standard `chat()`.
- **Pure telemetry formatting:** Keep telemetry snapshot aggregation in `src/agentdev/ui/telemetry.py` without Streamlit imports so it stays 100% unit-testable.
- **Single source of truth (post-`v0.12.0`):** `infill()`, `get_live_telemetry()`, `SlotTelemetry`, and `ServerLiveTelemetry` live in `agentkit.budget.providers.LlamaServerClient`.

## 2. Mechanisms

### 2.1 Fill-In-the-Middle (`/infill`) for `docstrings`
- `LlamaServerClient.infill(input_prefix, input_suffix, ...)` targets `llama-server`'s `/infill` endpoint (ideal for `Qwen2.5-Coder` models).
- When `AGENTDEV_USE_FIM=1`, `docstrings` tasks attempt `/infill` first and fall back seamlessly to `chat()` if the server returns an error or empty response.
- All outputs still pass through the AST Safety Guard before acceptance.

### 2.2 Live `/props` + `/slots` GPU & KV-Cache Telemetry
- `LlamaServerClient.get_live_telemetry()` queries `/props` and `/slots` to collect `online`, `model`, `n_ctx`, `busy_slots`, `total_slots`, `live_tps`, and `live_kv_cache_tokens`.
- `load_sidebar_llm_telemetry(session)` in `src/agentdev/ui/telemetry.py` merges live server telemetry with SQLite `llm_calls` aggregates (`avg_tps_db`, `total_cached_tokens_db`).
- Rendered in the `agentdev ui` sidebar as the **`Local LLM / GPU`** card refreshed on the active-page `@st.fragment` cadence.

## 3. Verification Requirements
- Unit tests covering `infill()` success and fallback to `chat()`, `/props` + `/slots` parsing, and `load_sidebar_llm_telemetry(session)` with both online and offline server states.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
