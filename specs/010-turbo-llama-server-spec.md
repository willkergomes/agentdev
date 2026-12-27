# Spec 010 — Turbo `LlamaServerClient` Protocol

**Status:** Implemented (`Wave 9`, `v0.9.0`)

## 1. Purpose & Design Invariants

Optimize unattended local inference throughput, context accuracy, and retry reliability against `llama-server` without sacrificing compatibility with OpenAI-compatible servers or older `llama.cpp` builds.

- **Zero mandatory server flags:** All turbo fields (`cache_prompt`, `response_format`, `/props`, `/tokenize`, `stop`) degrade gracefully when an endpoint does not support them.
- **Unattended timeout floor:** Keep `DEFAULT_UNATTENDED_TIMEOUT_SECONDS >= 180.0` and explicit `max_tokens`.
- **Single source of truth (post-`v0.12.0`):** Generic client primitives now live in `agentkit.budget.providers.LlamaServerClient` and `agentkit.budget.RetrySamplingPolicy`; `agentdev.infrastructure.llm.llama_server` is a pure re-export facade.

## 2. Capabilities

### 2.1 Prompt / KV Cache Reuse
- Sends `cache_prompt: true` on `llama-server` chat requests by default (overridable per call).
- Parses `timings.cache_n` (when returned by `llama-server`) into `LlmInvocationResult.cached_input_tokens`.
- Persists `cached_input_tokens` on `LlmCallORM` for live telemetry and FinOps reporting.

### 2.2 Constrained JSON Decoding with Fallback
- Supports `response_format` (`json_schema` / `json_object`).
- Performs an automatic single fallback retry without `response_format` on HTTP `400` or `422`, ensuring older or stricter backends continue to succeed cleanly.

### 2.3 Real Context-Budget Detection (`/props` & `/tokenize`)
- Queries `/props` to discover real server `n_ctx` and model metadata (`ServerProps`).
- Queries `/tokenize` to measure exact token length before dispatching large prompts, triggering AST scope splitting before hitting context overflow.

### 2.4 Docstring `stop` Sequences & Retry Sampling Escalation
- Passes targeted `stop` sequences for `docstrings` generation to reduce trailing chatter and wasted tokens.
- Escalates `temperature` and `seed` deterministically across retries via `RetrySamplingPolicy` (`for_attempt(attempt_no)`) and `client.with_sampling(params)` (preserving `_SanitizedCloudClient` wrapping for cloud tiers).

## 3. Verification Requirements
- Mock-transport unit tests (`tests/unit/test_llama_turbo.py`) verifying `cache_prompt: true`, `timings.cache_n` parsing, `response_format` HTTP `400`/`422` single fallback, `/props` + `/tokenize`, `stop` sequences, and retry sampling escalation.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
