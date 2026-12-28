# Wave 18B — Local Model Lifecycle, Hardware Presets (`gpu-6gb`) & Model-Affinity Scheduling

Implemented per [`specs/018-model-lifecycle-and-affinity-scheduler-spec.md`](../../specs/018-model-lifecycle-and-affinity-scheduler-spec.md) and `ADR-014`:
- Pure `domain/runtime.py` (6 presets defaulting to `gpu-6gb`, `CLI > ENV > Preset` resolver) and `domain/scheduling.py` (`score_task_affinity`, anti-starvation).
- Additive `LlmProfileSpec`, `SkillMetadata`, `LocalModelRuntimePort`, Alembic `0008_model_runtime_and_task_affinity`.
- Hybrid `infrastructure/llm/runtime_manager.py` (`ExternalLlamaAdapter`, `SubprocessLlamaLifecycleManager`, `LlamaRouterAdapter`) and `application/model_router.py`.
- Worker daemon, CLI (`agentdev worker` flags + `agentdev llm hw-presets/runtime`), UI (`LLM Tiers & Providers` presets expander + `vram_mb`/`vision` columns), tests, and `v0.18.0` docs sync.
