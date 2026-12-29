"""Thread-safe KV-cache prompt compiler wrapping `agentkit.prompts.PromptCompiler`."""

from __future__ import annotations

import re
import threading

from agentkit.prompts import (
    InMemoryPromptRegistry,
    LRUPromptPrefixCache,
    PersonaProfile,
    PromptCompiler,
    SkillSelectionRequest,
    SkillSpec,
)

_NON_SLUG_CHARS_RE = re.compile(r"[^a-z0-9._-]+")
_CACHE_LOCK = threading.RLock()
_DEFAULT_PREFIX_CACHE = LRUPromptPrefixCache(max_entries=128)


def _normalize_persona_id(role_id: str) -> str:
    return _NON_SLUG_CHARS_RE.sub("-", role_id.strip().lower()).strip(".-_") or "toolchain"


def clear_prompt_prefix_cache() -> None:
    """Clear the module-level Layer 1 prompt prefix cache (primarily for tests)."""
    with _CACHE_LOCK:
        _DEFAULT_PREFIX_CACHE.invalidate()


def compile_toolchain_prompt(
    *,
    role_id: str,
    system_preamble: str,
    user_prompt: str,
    rules_context: str = "",
    output_contract: str = "",
    dynamic_context: str = "",
    cache: LRUPromptPrefixCache | None = None,
) -> tuple[str, str, bool]:
    """Compile a 3-layer prompt keeping Layer 1 immutable for `llama-server` KV-cache hits.

    Layer 1 (`static_prefix`) contains only `(role_id, system_preamble, output_contract,
    rules_context)` so consecutive functions/files share a byte-identical `system_prompt`.
    Per-file source code, snippets, and retry feedback belong in `dynamic_context` /
    `user_prompt` (Layers 2/3).

    Returns:
        `(compiled.static_prefix, dynamic_user_prompt, compiled.cache_hit)`.
    """
    clean_rules = rules_context.strip()
    clean_dynamic = dynamic_context.strip()
    registry = InMemoryPromptRegistry()
    registry.register_persona(
        PersonaProfile(
            persona_id=_normalize_persona_id(role_id),
            role=role_id.strip() or "toolchain",
            system_preamble=system_preamble.strip() or "Follow instructions accurately.",
            output_contract=output_contract.strip(),
            max_skills=1 if clean_rules else 0,
        )
    )
    explicit_skills: tuple[str, ...] = ()
    if clean_rules:
        registry.register_skill(
            SkillSpec(
                skill_id="project-rules",
                summary="Project rules and active skill directives.",
                instructions=clean_rules,
                version="1.0",
                task_types=("toolchain",),
            )
        )
        explicit_skills = ("project-rules",)

    request = SkillSelectionRequest(
        persona_id=_normalize_persona_id(role_id),
        user_input=user_prompt,
        explicit_skills=explicit_skills,
        context_blocks={"dynamic": clean_dynamic} if clean_dynamic else {},
        include_skill_index=False,
    )
    eff_cache = cache if cache is not None else _DEFAULT_PREFIX_CACHE
    compiler = PromptCompiler(registry, prefix_cache=eff_cache)
    with _CACHE_LOCK:
        compiled = compiler.compile(request)

    dynamic_part = compiled.system_text[len(compiled.static_prefix) :].lstrip()
    dynamic_user_prompt = (
        f"{dynamic_part}\n\n{compiled.user_text}" if dynamic_part else compiled.user_text
    )
    return compiled.static_prefix, dynamic_user_prompt, compiled.cache_hit


__all__ = ["clear_prompt_prefix_cache", "compile_toolchain_prompt"]
