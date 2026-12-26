# Wave 1C — Python Tier 0/1 Toolchain & Unattended `llama-server` Client

Archived 3-Block Executor Prompt for Wave 1C (`v0.1.0` Part C).

## Block 1 — Scope & Files
- **Create:** `src/agentdev/infrastructure/llm/` (`__init__.py`, `llama_server.py`), `src/agentdev/infrastructure/toolchains/` (`__init__.py`, `ast_guard.py`, `python_toolchain.py`), `tests/unit/test_llama_and_python_toolchain.py`, `.agents/prompts/wave-1c-python-toolchain-and-llama.md`.
- **Edit:** `docs/SYNC_CONTEXT.md`.
- **Out of scope:** `run-once` orchestration loop (Wave 1D), `agentkit` integration (Wave 2), Streamlit UI (Wave 3), and `git push`.

## Block 2 — Exact Contracts & Edge Cases
- `LlamaServerClient`: dedicated unattended timeout (`>= 180s`), explicit `max_tokens=1536`, `/models` + `/health` fallback, `timings.predicted_per_second` telemetry, `<think>` and markdown fence stripping.
- `ast_guard`: AST logic-equivalence proof ignoring docstrings, bottom-up docstring insertion, deterministic AST repo-map.
- `PythonToolchainAdapter`: sanitized subprocess env (strips host API keys), `ProtectedPathPolicy` checks, Tier 0 `run_lint_fix`, Tier 1 `run_docstrings` (AST + `ruff` rollback), `run_docs_draft` (`<= 400` lines, rejects local absolute paths), `run_coverage_tests` (`pytest-cov` + `ruff` + `pytest` rollback).

## Block 3 — Verification Gate
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80` (all LLM calls mocked via `httpx.MockTransport`).
- 1 atomic English Conventional Commit: `feat(toolchain): add python tier 0-1 toolchain and unattended llama client`.
