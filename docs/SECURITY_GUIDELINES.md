# SECURITY_GUIDELINES.md (`agentdev`)

Mandatory security checklist (Hot document) for every wave, adapter, and PR.

## 1. Secrets & Repository Protection
- Never commit `.env`, `.env.*`, API keys, GitHub tokens, private keys (`*.pem`, `*.key`), or local SQLite databases (`*.db*`).
- Read local JSON/config files with `encoding="utf-8-sig"` and isolate automated tests from local `.env` files (`_env_file=None` or injected env mappings).
- Use `gh auth login` (OS keyring) as the primary GitHub PR authentication path; never persist raw `GITHUB_TOKEN` values inside repo files.

## 2. Path & Filesystem Guardrails (`ProtectedPathPolicy`)
- Every read and write operation inside a target repository MUST pass through `ProtectedPathPolicy`:
  - Reject empty paths, `..` traversal segments, and resolved paths escaping `repo_root`.
  - Block reads and writes on `.git/`, `.env*`, `*.pem`, `*.key`, and Cold archives (`docs/vault/`).
  - Block writes on `alembic/versions/*` and `.github/workflows/*` unless `allow_protected=True` is explicitly approved by a human.

## 3. Cloud Escalation & Prompt Safety
- Every call leaving the local machine (Tier 2/3 cloud providers) MUST pass through `agentkit.safety.InputGuard` plus secret/PII redaction (`CodeAndEnvRedactor` for DSNs, AWS keys, PEM blocks, `.env` assignments, and local user paths).
- Configure code-aware `GuardConfig` limits when inspecting source code/pytest tracebacks so legitimate long diffs and `====` separator lines are not falsely blocked as spam.
- Keep `block_prompt_injection=True` for untrusted external text (e.g., GitHub Issues, PR comments).
- Wrap untrusted source excerpts and tool outputs inside explicit XML envelopes.

## 4. Git Isolation & Supply Chain
- Execute all repo modifications inside dedicated `git worktree` checkouts under `~/.agentdev/worktrees/` (override via `AGENTDEV_HOME`).
- Never operate on or push to protected branches (`main`, `master`, `production`, `develop`).
- Open/reuse **Draft PRs** only — never auto-merge without explicit human policy.
- Sanitize environment variables passed to target-repo subprocesses (`pytest`, `ruff`, `mypy`) so host secrets and tokens do not leak into test execution.
- Run `pip-audit` in CI on every push and pull request.
