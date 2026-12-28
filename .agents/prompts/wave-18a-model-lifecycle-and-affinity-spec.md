# Wave 18A — Local Model Lifecycle, Hardware Presets & Model-Affinity Spec (`v0.18.0`)

## Block 1 — Goal & Scope
Define the executable contract (`specs/018`) and architecture decision (`ADR-014`) for embedded hybrid local model lifecycle management (`external`/`managed`/`router`), declarative hardware presets (`gpu-6gb-vulkan` through `workstation-48gb` & `cpu-only`) with `CLI > ENV > Preset` precedence, and anti-starvation Model-Affinity Batch Scheduling — strictly docs/spec-first with zero changes under `src/agentdev/`.

## Block 2 — Deliverables
- `specs/018-model-lifecycle-and-affinity-scheduler-spec.md`.
- `docs/ARCHITECTURE_DECISIONS.md` (`ADR-014`).
- `docs/ROADMAP.md` (`v1.0.0` moved to Wave 19), `docs/SYNC_CONTEXT.md`, and `README.md`.
- `tests/unit/test_config_and_cli.py` (enforce Spec `018` in `test_version_consistency_and_specs_governance()`).

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `docs(specs,adr): add Spec 018 and ADR-014 for model lifecycle, hardware presets, and affinity scheduling` (no `git push`).
