[1. GOAL & SCOPE — Wave 26.2 (v0.26.2): `.env` Auto-Load, Instant UI Caching, Live `llama-server` Status & `ui-audit` Preflight / `.venv` Boot]
Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines (`cli/commands_llm.py` is 392 lines — keep compact or add a small helper `src/agentdev/infrastructure/llm/doctor.py` if needed so every file stays comfortably <= 450 lines!), zero raw secrets in logs/prints/UI.

Files to create/edit:
- EDIT `src/agentdev/infrastructure/config.py` (add pure-Python `load_dotenv_if_present()`)
- EDIT `src/agentdev/cli/main.py` (call `load_dotenv_if_present()` at start of `main()`)
- EDIT `src/agentdev/ui/app.py` (call `load_dotenv_if_present()` in `render_app()`, replace broken nested `st.cache_resource` in `_cached_session_factory()` with module-level `_SESSION_FACTORY_CACHE: dict[str, sessionmaker[Session]] = {}`)
- EDIT `src/agentdev/ui/telemetry.py` (add module-level TTL cache `_LIVE_TELEMETRY_CACHE` with `DEFAULT_TELEMETRY_CACHE_TTL_SECONDS = 10.0`, `clear_telemetry_cache()`, `timeout_seconds=0.35`, and bypass cache whenever explicit `llm_client` is injected or `bypass_cache=True`)
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py` (add `VisualAuditReadiness`, `check_visual_audit_readiness()`, and resolve leading `python`/`python.exe` in `_boot_dev_server()` to `detect_project_venv_python(worktree)` when available)
- EDIT `src/agentdev/cli/commands_llm.py` (enrich `agentdev llm runtime status` with live `/health` probe + `/props`/`/slots` when 200 + `llama.pid` alive check + last line of `llama-stderr.log`; add `agentdev llm doctor [--project SLUG] [--home PATH]`)
- NEW `tests/unit/test_env_telemetry_and_preflight.py`
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.26.1` -> `0.26.2`), `docs/USER_GUIDE.md` (header `v0.26.2` + brief note on `.env` auto-load & `agentdev llm doctor`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-26-2-dotenv-ui-perf-and-preflight.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `config.py::load_dotenv_if_present(search_dirs: Sequence[Path] | None = None, *, override: bool = False, env: MutableMapping[str, str] | None = None) -> list[Path]`:
  - Auto-skip when `search_dirs is None and env is None and "PYTEST_CURRENT_TEST" in os.environ`.
  - Auto-skip when `target_env.get("AGENTDEV_NO_DOTENV", "").strip().lower() in ("1", "true", "yes", "on")`.
  - Default search dirs: `[Path.cwd(), resolve_agentdev_home(env=target_env).home_dir]` (deduplicated), loading `<dir>/.env` using `encoding="utf-8-sig"`.
  - Ignore blank lines / `#` comments; strip optional `export ` prefix; split on first `=`; strip matching surrounding `'` or `"` quotes; write `target_env[key] = value` only if `override or key not in target_env`. Never print/log values!
- `ui/app.py`: `_SESSION_FACTORY_CACHE: dict[str, sessionmaker[Session]] = {}` so `init_database()` runs once per DB path per process.
- `ui/telemetry.py`: `DEFAULT_TELEMETRY_CACHE_TTL_SECONDS = 10.0`, `clear_telemetry_cache()`, module cache keyed by `base_url` using `time.monotonic()`; pass `timeout_seconds=0.35` to `client.get_live_telemetry()`. Bypass cache when `llm_client is not None` or `bypass_cache=True`.
- `cli/commands_llm.py`:
  - `runtime status`: check `GET <root>/health` (timeout `1.0s`) -> `READY` (`200`), `LOADING` (`503`), `OFFLINE` (error/other). When `200`, fetch `get_live_telemetry(timeout_seconds=1.0)` for `model`, `n_ctx`, `slots`, `tps`. Also report `llama.pid` alive status (using `is_local_pid_alive`) and last non-empty line of `llama-stderr.log` if present.
  - `doctor [--project SLUG] [--home PATH]`: print (1) `.env` files present (`cwd` / `home`), (2) `llama-server` live health, (3) Cloudflare AI Gateway status, (4) LLM key summary counts (`SET`/`MISSING_KEY`/`NO_KEY_NEEDED`, never raw secrets), (5) `ui-audit` readiness (`check_visual_audit_readiness()`).
- `playwright_audit.py`:
  - `VisualAuditReadiness(ready: bool, checks: tuple[tuple[str, bool, str], ...], summary: str)`
  - `check_visual_audit_readiness(runtime_env: ProjectRuntimeEnv, *, has_vision_profile: bool = True) -> VisualAuditReadiness`
  - In `_boot_dev_server()`: if `cmd_parts[0]` lowercased is `"python"` or `"python.exe"`, replace with `detect_project_venv_python(worktree)` when it exists.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_env_telemetry_and_preflight.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-26-2-dotenv-ui-perf-and-preflight.md`.
- 1 atomic Conventional Commit in English: `fix(ops): auto-load .env, cache UI DB/telemetry, add live runtime status and ui-audit doctor (v0.26.2)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
