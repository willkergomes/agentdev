# Spec 003 — `agentkit` Escalation Ladder, Cloud Safety Gate, AST Auto-Split & Smart Breaker

**Status:** Planned (`Wave 2B` — target `agentdev v0.2.0`)

## 1. `agentkit` Integration Boundary (`ADR-005`)

- Reuse `agentkit v0.4.0+` subpackages `budget`, `safety`, and `structured` without duplicating quota, circuit-breaker, or PII/secret redaction logic.
- **Public CI self-containment:** vendored into `src/agentdev/_vendor/agentkit/` via `agentkit`'s `tools/vendor.py` (with `VENDOR_MANIFEST.json` SHA-256 checksums), while allowing local editable installs (`pip install -e ..\agentkit`) until `wenna-agentkit` is published on PyPI.
- Guardrail exemption note: vendored files under `src/agentdev/_vendor/` are excluded from the `<= 450` lines/module edit ceiling (they are external upstream code tracked by checksum).

## 2. Per-Tier `ModelGateway` (`src/agentdev/infrastructure/llm/gateway.py`)

- Instantiate **one `BudgetRouter` per LLM tier** (`Tier 1`, `Tier 2`, `Tier 3`) sharing a single `SQLiteQuotaLedger` under `<AGENTDEV_HOME>/quota_ledger.db`.
- **Critical invariant:** a transient infrastructure error in Tier 1 (`llama-server` timeout/connect/5xx) MUST NEVER jump silently into Tier 2/3 paid cloud profiles. Cross-tier escalation occurs only via `ReflectionPolicy` in `domain/escalation.py`.
- Tier 1 `RouterConfig` sets `reservation_ttl_sec = 300.0` so reservations survive unattended `180s+` local calls.

## 3. Cloud Safety Gate (`src/agentdev/infrastructure/llm/safety.py`)

Every prompt leaving the local machine (Tier 2 or Tier 3) MUST pass through:
1. **`CodeAndEnvRedactor`** (custom `TextRedactor` layered alongside `agentkit.safety.default_redactors()`):
   - Database DSNs with embedded credentials (`postgresql://user:pass@host`, `mysql://...`, `redis://...`)
   - AWS access keys (`AKIA[0-9A-Z]{16}`)
   - PEM private key blocks (`-----BEGIN ... PRIVATE KEY-----`)
   - `.env`-style secret assignments (`*_SECRET=...`, `*_PASSWORD=...`, `*_TOKEN=...`, `*_API_KEY=...`)
   - Local absolute user paths (`C:\Users\...`, `/home/...`)
2. **Code-aware `InputGuard` configuration** for repository source and `pytest` tracebacks:
   - `GuardConfig(max_chars=32_000, max_lines=600, max_repeated_char_run=120, max_duplicate_line_ratio=0.90, block_prompt_injection=False, wrap_untrusted_envelope=True, envelope_tag="repo_source")`
   - External untrusted text (e.g., GitHub Issues/PR bodies in Wave 4+) MUST keep `block_prompt_injection=True`.
3. Persist aggregate `redactions_count` on `LlmCallORM` (never store raw redacted secrets).

## 4. Pure Smart Circuit Breaker & Reflection Policy (`src/agentdev/domain/escalation.py`)

Pure-domain decision function `decide_reflection(...) -> ReflectionDecision`:

| `FailureCategory` | Condition | `ReflectionDecision` |
| --- | --- | --- |
| `INFRA_TRANSIENT` | timeout, connect error, 5xx, RPM/TPM 429 | `WAIT_OR_FAILOVER_SAME_TIER` (never escalate to paid) |
| `INFRA_FATAL` | daily quota exhausted, auth error, 404 model, spend cap | `WAIT_OR_FAILOVER_SAME_TIER` (or `BLOCK_HUMAN` if no healthy sibling) |
| `CAPACITY_SCOPE` | file `> 400` lines, ctx overflow, truncated output | `SPLIT_SUBTASKS` if `depth < max_subtask_depth`, else `ESCALATE_NEXT_TIER` |
| `CAPACITY_REASONING` | retry budget left on current tier (`retries < max_retries_per_tier`) | `RETRY_SAME_TIER` |
| `CAPACITY_REASONING` | retries exhausted & `current_tier < max_tier_allowed` | `ESCALATE_NEXT_TIER` (for Tier 3: `BLOCK_HUMAN` unless `tier3_auto_budget_micro_usd > 0`) |
| `CAPACITY_REASONING` | retries exhausted & at `max_tier_allowed` | `BLOCK_HUMAN` |
| `SAFETY_BLOCKED` | path guard, secret leak, or injection reject | `ROLLBACK_STOP` |

## 5. AST Auto-Split (`src/agentdev/application/splitter.py`)

- When a Python file exceeds `MAX_LOCAL_FILE_LINES` (`400`) or hits `CAPACITY_SCOPE` at `depth < limits.max_subtask_depth`:
  - Parse top-level classes and functions via `ast`.
  - Group contiguous symbols into balanced child chunks targeting `<= 250` lines each.
  - Persist child `TaskORM` rows (`parent_task_id = task.id`, `depth = task.depth + 1`, `target_symbol = "<sym_a>,<sym_b>"`, `state = READY`) and transition parent to `WAITING_SUBTASKS`.
  - Parent transitions to `SUCCEEDED` once all child subtasks succeed (or `FAILED` / `BLOCKED_HUMAN` if any child fails).

## 6. FinOps Baseline Telemetry

- Compute `baseline_cloud_cost_micro_usd` (integer `micro_usd`, e.g., reference frontier pricing rates configured in `TierPricing`) and `cloud_tokens_saved` for every Tier 0/1 execution that avoids a frontier cloud call.
