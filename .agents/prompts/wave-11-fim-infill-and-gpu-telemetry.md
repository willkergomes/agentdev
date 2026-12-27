# Wave 11 — FIM (`/infill`) Docstrings & Live GPU Telemetry (`v0.11.0`)

## Block 1 — Goal & Scope
Add opt-in Fill-In-the-Middle (`/infill`) completion for `docstrings` (with transparent fallback to `chat()`) and display live `llama-server` `/props` + `/slots` GPU/KV-cache telemetry in the Streamlit sidebar.

## Block 2 — Deliverables
- `LlamaServerClient.infill()` + optional `AGENTDEV_USE_FIM=1` path for `docstrings` verified by the AST Safety Guard.
- `LlamaServerClient.get_live_telemetry()` querying `/props` and `/slots`.
- Pure `src/agentdev/ui/telemetry.py` (`load_sidebar_llm_telemetry`) merging live metrics with DB `llm_calls` aggregates.
- Live **`Local LLM / GPU`** sidebar card in `src/agentdev/ui/app.py`, unit tests, and release bump to `0.11.0`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(llm,ui): release v0.11.0 with FIM /infill docstrings and live GPU/slots sidebar telemetry` (`b8d3693`, no `git push`).
