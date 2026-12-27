# Wave 12 — De-Vendoring & `agentkit v0.5.1` Adoption (`v0.12.0`)

## Block 1 — Goal & Scope
Remove `src/agentdev/_vendor/agentkit/` completely (~6K lines deleted), consume `agentkit>=0.5.1` directly with zero temporary shims, and keep CI reproducible via the public GitHub tag `v0.5.1`.

## Block 2 — Deliverables
- Wave A (`73b292c`): Delete `src/agentdev/_vendor/`, declare `agentkit>=0.5.0` in `pyproject.toml`, convert `llama_server.py`/`safety.py` into thin facades.
- Wave B (`a945fda`): Delegate `TieredModelGateway` (`gateway.py`) to `agentkit.budget.TieredBudgetRouter` and `build_retry_llm_client` (`reflection_runner.py`) to `RetrySamplingPolicy` + `_SanitizedCloudClient.with_sampling()`.
- Wave C (`765b8e6`): Release `0.12.0`, sync `specs/003`, `ADR-005`, `ROADMAP.md`, `SYNC_CONTEXT.md`, and run `pip-audit`.
- Follow-up (`5a1d83f`): Upgrade to `agentkit>=0.5.1` (PEP 561 `py.typed`, PEP 639 `license = "MIT"`, fixed `HttpTransport` signature check), remove temporary `_HttpxTransportAdapter` and `mypy` `ignore_missing_imports` override, and pin CI to `@v0.5.1`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues, zero `agentkit` override)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commits: `73b292c`, `a945fda`, `765b8e6`, `5a1d83f` (no `git push`).
