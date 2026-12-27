# Wave 9 — Turbo `LlamaServerClient` Protocol (`v0.9.0`)

## Block 1 — Goal & Scope
Upgrade `LlamaServerClient` to take full advantage of `llama-server` features for unattended local inference: KV-cache reuse, constrained JSON decoding with graceful fallback, real context-budget checks, docstring `stop` sequences, and retry sampling escalation.

## Block 2 — Deliverables
- `cache_prompt: true` default and `timings.cache_n` persisted into `LlmCallORM.cached_input_tokens`.
- `response_format` (`json_schema`/`json_object`) with automatic single fallback retry on HTTP `400`/`422`.
- `/props` + `/tokenize` real context-window budget inspection before dispatching oversized prompts.
- Targeted docstring `stop` sequences and `build_retry_llm_client` (`seed`/`temperature` escalation).
- `tests/unit/test_llama_turbo.py` and version bump to `0.9.0`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(llm): release v0.9.0 with llama-server KV cache, JSON schema decoding, /props+/tokenize, and retry sampling` (`86ea083`, no `git push`).
