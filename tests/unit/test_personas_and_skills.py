"""Unit tests for cosmic naming, personas domain, SkillLoader, advisor, and Alembic 0006."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentdev.application.persona_advisor import PersonaAdvisorService
from agentdev.domain.cosmic_names import (
    COSMIC_POOLS,
    CosmicScale,
    generate_cosmic_worker_id,
)
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TierLevel
from agentdev.domain.personas import (
    BUILTIN_PERSONA_PRESETS,
    PersonaProfile,
    SkillMetadata,
    get_persona_preset,
    is_action_allowed,
    list_persona_preset_ids,
    resolve_effective_llm_chain,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.db.repositories_personas import (
    PersonaProfileCache,
    PersonaProfileRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult
from agentdev.infrastructure.skills import SkillLoader, parse_skill_markdown

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_cosmic_worker_id_scale_and_collision_avoidance() -> None:
    assert generate_cosmic_worker_id("architect").startswith("arch-")
    assert generate_cosmic_worker_id("developer").startswith("dev-")
    assert generate_cosmic_worker_id("qa").startswith("qa-")
    assert generate_cosmic_worker_id("cfo").startswith("cfo-")
    assert generate_cosmic_worker_id("product_manager").startswith("pm-")
    assert generate_cosmic_worker_id("tester").startswith("tst-")

    # Collision avoidance across the entire star pool appends ordinal suffix
    star_ids = {f"arch-{name}" for name in COSMIC_POOLS[CosmicScale.STAR]}
    next_arch = generate_cosmic_worker_id("architect", existing_ids=star_ids)
    assert next_arch == "arch-sirius-2"


def test_personas_validation_and_effective_llm_chain() -> None:
    ids = list_persona_preset_ids()
    assert "ceo" in ids and "architect" in ids and "doc_specialist" in ids
    assert "designer" in ids and "devops" in ids
    assert len(BUILTIN_PERSONA_PRESETS) == 13

    arch = get_persona_preset("architect")
    dev = get_persona_preset("developer")
    assert is_action_allowed(arch, "draft_spec") is True
    assert is_action_allowed(arch, "edit_worktree") is False
    assert is_action_allowed(dev, "edit_worktree") is True

    with pytest.raises(ValueError, match="Unknown persona preset"):
        get_persona_preset("wizard")
    with pytest.raises(ValueError, match="Unknown action"):
        PersonaProfile(
            role_id="x",
            short_prefix="x",
            display_name="X",
            cosmic_scale=CosmicScale.MOON,
            mission="",
            allowed_actions=("nuke_prod",),
            allowed_task_types=(),
            suggested_skills=(),
            default_llm_chain=("local-llama",),
            max_tier=1,
        )

    # Project T1 clamps Architect T3 chain down to empty (no T2/T3 allowed)
    assert resolve_effective_llm_chain(1, arch) == ()
    # Project T2 clamps Architect T3 chain to T2 only
    assert resolve_effective_llm_chain(2, arch) == ("gemini-t2-flash",)
    # Skill override narrows Developer to local-llama only
    doc_skill = SkillMetadata(
        skill_id="python-docstrings-fim",
        title="Docstrings",
        description="Local FIM",
        source="builtin",
        source_path="builtin:python-docstrings-fim",
        recommended_max_tier=1,
        override_llm_chain=("local-llama",),
    )
    assert resolve_effective_llm_chain(3, dev, doc_skill) == ("local-llama",)

    # Using available_profiles lookup
    specs = (
        LlmProfileSpec("custom-local", TierLevel.LOCAL, "llama_server", "m1"),
        LlmProfileSpec("custom-t2", TierLevel.CLOUD_FREE, "gemini", "m2"),
    )
    custom_role = PersonaProfile(
        role_id="custom",
        short_prefix="cst",
        display_name="Custom",
        cosmic_scale=CosmicScale.MOON,
        mission="",
        allowed_actions=("read_repo",),
        allowed_task_types=(),
        suggested_skills=(),
        default_llm_chain=("custom-local", "custom-t2"),
        max_tier=2,
    )
    assert resolve_effective_llm_chain(1, custom_role, available_profiles=specs) == (
        "custom-local",
    )


def test_skill_loader_precedence_no_copy_and_bom(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    global_dir = tmp_path / "global_skills"
    proj_skill_dir = repo / ".agents" / "skills" / "python-clean-code"
    global_skill_dir = global_dir / "python-clean-code"
    proj_skill_dir.mkdir(parents=True)
    global_skill_dir.mkdir(parents=True)

    # Write UTF-8 BOM SKILL.md in both project and global
    (proj_skill_dir / "SKILL.md").write_bytes(
        (
            "\ufeff---\n"
            "skill_id: python-clean-code\n"
            "title: Repo Clean Code\n"
            "recommended_max_tier: 1\n"
            "override_llm_chain: [local-llama]\n"
            "---\n"
            "Repo-specific coding guidelines.\n"
        ).encode("utf-8")
    )
    (global_skill_dir / "SKILL.md").write_text(
        "---\nskill_id: python-clean-code\ntitle: Global Clean Code\nrecommended_max_tier: 2\n---\n"
        "Global guidelines.\n",
        encoding="utf-8",
    )

    loader = SkillLoader(global_skills_dir=global_dir)
    # Default precedence picks project over global over builtin
    resolved = loader.resolve("python-clean-code", project_root=repo)
    assert resolved is not None
    assert resolved.source == "project"
    assert resolved.title == "Repo Clean Code"
    assert resolved.override_llm_chain == ("local-llama",)

    # Explicit namespace selects exact origin
    assert loader.resolve("global:python-clean-code", project_root=repo).source == "global"  # type: ignore[union-attr]
    assert loader.resolve("builtin:python-clean-code", project_root=repo).source == "builtin"  # type: ignore[union-attr]

    # Never copies project skills into global directory
    assert [p.name for p in global_dir.iterdir()] == ["python-clean-code"]
    parsed = parse_skill_markdown(proj_skill_dir / "SKILL.md", source="project", fallback_id="fb")
    assert parsed.skill_id == "python-clean-code"


def test_persona_repository_cache_and_advisor(tmp_path: Path) -> None:
    PersonaProfileCache.invalidate()
    LlmProfileCache.invalidate()
    repo_dir = tmp_path / "demo"
    repo_dir.mkdir()
    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            ProjectRepository(session).add(
                slug="demo",
                name="Demo",
                local_path=str(repo_dir),
                max_tier_allowed=2,
            )
            LlmProfileRepository(session).apply_preset("gemini-efficiency")
            repo = PersonaProfileRepository(session)
            seeded = repo.seed_builtin_presets()
            session.commit()
            assert len(seeded) == 13

            first = PersonaProfileCache.get_profiles(session)
            second = PersonaProfileCache.get_profiles(session)
            assert first is second

            class _FakeLlm(LlamaServerClient):
                def chat(  # type: ignore[override]
                    self,
                    system_prompt: str,
                    user_prompt: str,
                    **kwargs: object,
                ) -> LlmInvocationResult:
                    return LlmInvocationResult(
                        ok=True,
                        text="---\nskill_id: demo-arch\n---\nDraft skill.",
                        model="fake",
                        input_tokens=10,
                        output_tokens=12,
                        latency_ms=5,
                    )

            rec = PersonaAdvisorService().recommend(
                session,
                "architect",
                project_slug="demo",
                llm_client=_FakeLlm(),
            )
            assert rec.effective_max_tier == 2
            assert rec.recommended_llm_chain == ("gemini-t2-flash",)
            assert rec.draft_skill_markdown is not None
            assert "demo-arch" in rec.draft_skill_markdown

            assert repo.delete("architect") is True
            assert repo.delete("architect") is False
            session.commit()
    finally:
        engine.dispose()


def test_alembic_0006_roundtrip_via_subprocess(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0006.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{db_file.resolve().as_posix()}"
    for cmd in (
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        [sys.executable, "-m", "alembic", "downgrade", "-1"],
        [sys.executable, "-m", "alembic", "upgrade", "head"],
    ):
        proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True)
        assert proc.returncode == 0, f"{cmd} failed:\n{proc.stdout}\n{proc.stderr}"
