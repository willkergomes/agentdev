# Delta-Spec Prompt — Wave 18D (`AGENTDEV_LLAMA_CACHE`, Open `v1.0.0`, Orchestrator Protocol & Multi-Project Skills)

## Block 1 — Surgical Scope & Line Budgets
Repo: `D:\Projects\api\agentdev` (NO `git push`). Keep every `.py` in `src/agentdev/` `<= 450` lines (`worker/daemon.py`, `application/runner.py`, `ui/app.py` untouched).

1. **Open `v1.0.0` Milestone (no fixed Wave number):**
   - `docs/ROADMAP.md` & `docs/SYNC_CONTEXT.md`: rename `Wave 19 (v1.0.0)` to **`v1.0.0 — Public Stability & Multi-Language Validation (Open Milestone)`** and set `Next Milestone` in `SYNC_CONTEXT.md` to `Open (next Wave TBD before v1.0.0)`.
2. **Orchestrator Protocol (`Delta-Spec + Model Routing`):**
   - `.agents/ORCHESTRATOR_ARCHITECT.md`: document standard delegation to `agentdev-executor` with compact Delta-Spec 3-Block Prompts and model routing (`flash_lite`, `flash`, `pro`).
3. **`--llama-cache` / `AGENTDEV_LLAMA_CACHE` / `LLAMA_CACHE` Support:**
   - `src/agentdev/domain/runtime.py`, `src/agentdev/infrastructure/llm/runtime_manager.py`, `src/agentdev/cli/commands_flow.py`, `src/agentdev/cli/commands_llm.py`, `specs/018-model-lifecycle-and-affinity-scheduler-spec.md`.
4. **Global & Project-Specific `SKILL.md` Files:**
   - 6 global skills under `C:\Users\Will\.agentdev\skills\<skill-id>\SKILL.md` and 9 project-specific skills across `agentdev`, `agentkit`, `agentkit-java`, `cow-vision-agent`, `sample-web`, `adv-ai`, and `bar-ai`.
5. **User Guide & Tests:**
   - `docs/USER_GUIDE.md` (`AGENTDEV_LLAMA_CACHE` + Skills Guide `project > global > builtin`).
   - `tests/unit/test_model_lifecycle_and_affinity.py`.
   - `docs/SYNC_CONTEXT.md` synced.

## Block 2 — Specific Pitfalls
- Ensure `SubprocessLlamaLifecycleManager` only passes `env=...` to `self._popen_fn` when `llama_cache_dir` is set.
- Verify all `SKILL.md` files parse cleanly with `SkillLoader` (`utf-8-sig`, single-line frontmatter).
- Keep `runtime_manager.py` `<= 450` lines.

## Block 3 — Verification Gate & Commit
- Run `ruff check .`, `mypy src`, and `pytest --cov=agentdev --cov-fail-under=80`.
- Create 1 atomic Conventional Commit in `D:\Projects\api\agentdev` (NO `git push`):
  `feat(runtime,skills,docs): add AGENTDEV_LLAMA_CACHE, open v1.0.0 milestone, orchestrator protocol, and multi-project SKILL.md catalog`
