"""Unit tests for Wave 34: `agentkit.prompts` SkillLoader & KV-cache PromptCompiler."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from agentkit.prompts import LRUPromptPrefixCache
from agentkit.prompts import load_skill_markdown as real_load_skill_markdown

from agentdev.infrastructure.llm import (
    LlmInvocationResult,
    clear_prompt_prefix_cache,
    compile_toolchain_prompt,
)
from agentdev.infrastructure.skills import BUILTIN_SKILLS, SkillLoader, parse_skill_markdown
from agentdev.infrastructure.toolchains import PythonToolchainAdapter


class _RecordingDocLlm:
    """Stub LLM client capturing `(system_prompt, user_prompt)` calls."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str]] = []

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        **_kwargs: object,
    ) -> LlmInvocationResult:
        self.calls.append((system_prompt, user_prompt))
        return LlmInvocationResult(
            ok=True,
            text=self.reply,
            model="local-test",
            input_tokens=16,
            output_tokens=8,
            latency_ms=1,
        )


def test_builtin_skills_use_semantic_tier_local() -> None:
    assert BUILTIN_SKILLS["python-docstrings-fim"].override_llm_chain == ("tier:local",)
    assert BUILTIN_SKILLS["lint-hygiene"].override_llm_chain == ("tier:local",)


def test_parse_skill_markdown_delegates_and_extracts_metadata(tmp_path: Path) -> None:
    skill_md = tmp_path / "SKILL.md"
    skill_md.write_text(
        (
            "---\n"
            "skill_id: visual-qa\n"
            "title: Visual QA\n"
            "summary: Inspect rendered screens using VLM.\n"
            "task_types: [ui-audit, context]\n"
            "recommended_max_tier: 2\n"
            "override_llm_chain: [tier:local-vision, gemini-t2-flash]\n"
            "max_context_tokens: 16384\n"
            "min_context_tokens: 4096\n"
            "requires_vision: true\n"
            "temperature: 0.15\n"
            "---\n"
            "Verify layout alignment and contrast ratios carefully.\n"
        ),
        encoding="utf-8",
    )

    with patch(
        "agentdev.infrastructure.skills.loader.load_skill_markdown",
        wraps=real_load_skill_markdown,
    ) as spy:
        meta = parse_skill_markdown(skill_md, source="project", fallback_id="fallback")

    assert spy.call_count == 1
    assert meta.skill_id == "visual-qa"
    assert meta.title == "Visual QA"
    assert meta.description == "Inspect rendered screens using VLM."
    assert meta.task_types == ("ui-audit", "context")
    assert meta.recommended_max_tier == 2
    assert meta.override_llm_chain == ("tier:local-vision", "gemini-t2-flash")
    assert meta.max_context_tokens == 16_384
    assert meta.min_context_tokens == 4_096
    assert meta.requires_vision is True
    assert meta.temperature == 0.15
    assert "layout alignment" in meta.body_excerpt


def test_parse_skill_markdown_falls_back_for_frontmatterless_file(tmp_path: Path) -> None:
    legacy = tmp_path / "SKILL.md"
    legacy.write_text("Legacy instructions without YAML frontmatter.\n", encoding="utf-8")

    meta = parse_skill_markdown(legacy, source="global", fallback_id="legacy-skill")
    assert meta.skill_id == "legacy-skill"
    assert meta.source == "global"
    assert meta.description == "Legacy instructions without YAML frontmatter."
    assert "Legacy instructions" in meta.body_excerpt


def test_skill_loader_scoped_registry_precedence_and_shadowing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    global_dir = tmp_path / "global"
    proj_skill = repo / ".agents" / "skills" / "lint-hygiene"
    glob_skill = global_dir / "lint-hygiene"
    proj_skill.mkdir(parents=True)
    glob_skill.mkdir(parents=True)

    (proj_skill / "SKILL.md").write_text(
        "---\nskill_id: lint-hygiene\ntitle: Project Lint\nsummary: Project override.\n---\n"
        "Run ruff strictly.\n",
        encoding="utf-8",
    )
    (glob_skill / "SKILL.md").write_text(
        "---\nskill_id: lint-hygiene\ntitle: Global Lint\nsummary: Global override.\n---\n"
        "Run ruff globally.\n",
        encoding="utf-8",
    )

    loader = SkillLoader(global_skills_dir=global_dir)
    active = loader.discover(project_root=repo, include_shadowed=False)
    matching_active = [s for s in active if s.skill_id == "lint-hygiene"]
    assert len(matching_active) == 1
    assert matching_active[0].source == "project"

    shadowed = loader.discover(project_root=repo, include_shadowed=True)
    matching_sources = [s.source for s in shadowed if s.skill_id == "lint-hygiene"]
    assert matching_sources == ["project", "global", "builtin"]

    assert loader.resolve("LINT-HYGIENE", project_root=repo).source == "project"  # type: ignore[union-attr]
    assert loader.resolve("global:lint-hygiene", project_root=repo).source == "global"  # type: ignore[union-attr]
    assert loader.resolve("builtin:lint-hygiene", project_root=repo).source == "builtin"  # type: ignore[union-attr]
    assert (
        loader.resolve("builtin:lint-hygiene", project_root=repo).override_llm_chain  # type: ignore[union-attr]
        == ("tier:local",)
    )
    assert loader.resolve("unknown:lint-hygiene", project_root=repo) is None
    assert loader.resolve("project:", project_root=repo) is None


def test_compile_toolchain_prompt_caches_byte_identical_static_prefix() -> None:
    clear_prompt_prefix_cache()
    sys1, usr1, hit1 = compile_toolchain_prompt(
        role_id="docs-draft",
        system_preamble="Write concise Markdown.",
        rules_context="Follow clean architecture.",
        output_contract="Respond in Markdown only.",
        dynamic_context="Source (a.py):\ndef a(): pass",
        user_prompt="Instruction: Document a.py",
    )
    sys2, usr2, hit2 = compile_toolchain_prompt(
        role_id="docs-draft",
        system_preamble="Write concise Markdown.",
        rules_context="Follow clean architecture.",
        output_contract="Respond in Markdown only.",
        dynamic_context="Source (b.py):\ndef b(): pass",
        user_prompt="Instruction: Document b.py",
    )

    assert hit1 is False
    assert hit2 is True
    assert sys1 == sys2
    assert "Follow clean architecture." in sys1
    assert "Respond in Markdown only." in sys1
    assert "a.py" not in sys1 and "b.py" not in sys1
    assert "a.py" in usr1 and "b.py" in usr2

    custom_cache = LRUPromptPrefixCache(max_entries=4)
    _, _, custom_hit1 = compile_toolchain_prompt(
        role_id="docstrings",
        system_preamble="Write docstring.",
        user_prompt="def x(): pass",
        cache=custom_cache,
    )
    _, _, custom_hit2 = compile_toolchain_prompt(
        role_id="docstrings",
        system_preamble="Write docstring.",
        user_prompt="def y(): pass",
        cache=custom_cache,
    )
    assert custom_hit1 is False
    assert custom_hit2 is True


def test_python_toolchain_docstrings_emits_identical_system_prompt(tmp_path: Path) -> None:
    clear_prompt_prefix_cache()
    src = tmp_path / "multi.py"
    src.write_text(
        "def alpha(x: int) -> int:\n    return x + 1\n\n"
        "def beta(y: int) -> int:\n    return y * 2\n",
        encoding="utf-8",
    )
    llm = _RecordingDocLlm("Return computed integer.")
    outcome = PythonToolchainAdapter().run_docstrings(
        tmp_path,
        "multi.py",
        llm,  # type: ignore[arg-type]
        dry_run=True,
        use_fim=False,
    )

    assert outcome.ok
    assert len(llm.calls) == 2
    assert llm.calls[0][0] == llm.calls[1][0]
    assert "alpha" not in llm.calls[0][0]
    assert "beta" not in llm.calls[1][0]
    assert "beta" in llm.calls[0][1]
    assert "alpha" in llm.calls[1][1]
