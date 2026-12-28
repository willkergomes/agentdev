"""Unit tests for config, CLI skeleton, and architecture invariants."""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest

from agentdev import __version__
from agentdev.cli.main import main
from agentdev.domain import MAX_MODULE_LINES
from agentdev.infrastructure.config import (
    ensure_runtime_dirs,
    load_json_utf8_sig,
    resolve_agentdev_home,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "agentdev"
DOMAIN_ROOT = SRC_ROOT / "domain"

FORBIDDEN_DOMAIN_IMPORTS = frozenset(
    {"sqlalchemy", "alembic", "streamlit", "httpx", "subprocess", "pydantic"}
)


def test_resolve_agentdev_home_precedence(tmp_path: Path) -> None:
    env_home = tmp_path / "env_home"
    cli_home = tmp_path / "cli_home"

    from_env = resolve_agentdev_home(env={"AGENTDEV_HOME": str(env_home)})
    assert from_env.home_dir == env_home.resolve()
    assert from_env.db_path == env_home.resolve() / "state.db"
    assert from_env.logs_dir == env_home.resolve() / "logs"
    assert from_env.worktrees_dir == env_home.resolve() / "worktrees"

    from_cli = resolve_agentdev_home(
        env={"AGENTDEV_HOME": str(env_home)},
        home_override=cli_home,
    )
    assert from_cli.home_dir == cli_home.resolve()

    ensure_runtime_dirs(from_cli)
    assert from_cli.home_dir.is_dir()
    assert from_cli.logs_dir.is_dir()
    assert from_cli.worktrees_dir.is_dir()


def test_resolve_agentdev_home_default_when_env_empty() -> None:
    paths = resolve_agentdev_home(env={})
    assert paths.home_dir == Path.home() / ".agentdev"


def test_load_json_utf8_sig_handles_bom(tmp_path: Path) -> None:
    payload_file = tmp_path / "bom.json"
    payload_file.write_bytes(b'\xef\xbb\xbf{"ok": true, "count": 3}\n')
    data = load_json_utf8_sig(payload_file)
    assert data == {"ok": True, "count": 3}


def test_cli_init_status_and_version(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "agentdev-home"

    rc_status_missing = main(["status", "--home", str(home)])
    assert rc_status_missing == 0
    assert "missing" in capsys.readouterr().out

    rc_init = main(["init", "--home", str(home)])
    assert rc_init == 0
    init_out = capsys.readouterr().out
    assert "Initialized agentdev home" in init_out
    assert (home / "logs").is_dir()
    assert (home / "worktrees").is_dir()

    rc_status_ok = main(["status", "--home", str(home)])
    assert rc_status_ok == 0
    status_out = capsys.readouterr().out
    assert "initialized" in status_out
    assert "wal" in status_out.lower()
    assert "projects:    0" in status_out

    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_cli_project_add_list_and_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "agentdev-home"
    fake_repo = tmp_path / "my-repo"
    fake_repo.mkdir()

    assert main(["project", "list", "--home", str(home)]) == 0
    assert "(no projects registered)" in capsys.readouterr().out

    missing_path = str(tmp_path / "missing")
    assert main(["project", "add", "bad", "--path", missing_path, "--home", str(home)]) == 1
    assert "does not exist" in capsys.readouterr().out

    rc_add = main(
        [
            "project",
            "add",
            "demo",
            "--path",
            str(fake_repo),
            "--lang",
            "pt-BR",
            "--max-tier",
            "2",
            "--home",
            str(home),
        ]
    )
    assert rc_add == 0
    assert "Registered project 'demo'" in capsys.readouterr().out

    rc_dup = main(["project", "add", "demo", "--path", str(fake_repo), "--home", str(home)])
    assert rc_dup == 1
    assert "already registered" in capsys.readouterr().out

    assert main(["project", "list", "--home", str(home)]) == 0
    list_out = capsys.readouterr().out
    assert "demo |" in list_out
    assert "lang=pt-BR" in list_out
    assert "max_tier=2" in list_out

    assert main(["project", "set-tier", "demo", "3", "--home", str(home)]) == 0
    assert "max_tier_allowed -> T3" in capsys.readouterr().out
    assert main(["project", "set-tier", "missing", "1", "--home", str(home)]) == 1
    assert "unknown project slug" in capsys.readouterr().out
    uninit = tmp_path / "uninit-home"
    assert main(["project", "set-tier", "demo", "1", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out
    assert main(["logs", "--list", "--home", str(uninit)]) == 0
    assert "workers:" in capsys.readouterr().out.lower()
    assert main(["logs", "--worker", "w1", "--home", str(uninit)]) == 0
    assert "no log entries" in capsys.readouterr().out.lower()
    assert main(["logs", "--task", "1", "--home", str(uninit)]) == 0
    assert "no log entries" in capsys.readouterr().out.lower()
    assert main(["goal", "list", "--home", str(uninit)]) == 0
    assert "no goals" in capsys.readouterr().out.lower()

    from agentdev.infrastructure.db import create_session_factory, init_database
    from agentdev.infrastructure.db.repositories import ProjectRepository

    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            repo = ProjectRepository(session)
            assert repo.update_max_tier("demo", 0) is not None
            assert repo.update_max_tier("missing", 1) is None
            with pytest.raises(ValueError, match="between 0 and 3"):
                repo.update_max_tier("demo", 4)
            with pytest.raises(ValueError, match="between 0 and 3"):
                repo.update_max_tier("demo", -1)
    finally:
        engine.dispose()


def test_architecture_guardrail_module_line_limit() -> None:
    py_files = sorted(SRC_ROOT.rglob("*.py"))
    assert py_files, "Expected Python modules under src/agentdev/"
    for py_file in py_files:
        line_count = len(py_file.read_text(encoding="utf-8").splitlines())
        assert line_count <= MAX_MODULE_LINES, (
            f"{py_file.relative_to(REPO_ROOT)} has {line_count} lines "
            f"(limit: {MAX_MODULE_LINES})"
        )


def test_architecture_guardrail_domain_pure_imports() -> None:
    py_files = sorted(DOMAIN_ROOT.rglob("*.py"))
    assert py_files, "Expected Python modules under src/agentdev/domain/"
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in FORBIDDEN_DOMAIN_IMPORTS, (
                        f"Forbidden import '{alias.name}' in {py_file.relative_to(REPO_ROOT)}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in FORBIDDEN_DOMAIN_IMPORTS, (
                    f"Forbidden import-from '{node.module}' in {py_file.relative_to(REPO_ROOT)}"
                )


def test_version_consistency_and_specs_governance() -> None:
    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["project"]["version"] == __version__

    required_files = (
        "AGENTS.md",
        "README.md",
        "docs/USER_GUIDE.md",
        "docs/SYNC_CONTEXT.md",
        "docs/SECURITY_GUIDELINES.md",
        "docs/ARCHITECTURE_DECISIONS.md",
        "docs/ROADMAP.md",
        "specs/000-architecture-and-governance.md",
        "specs/001-persistence-and-worktree-spec.md",
        "specs/002-python-toolchain-and-runner-spec.md",
        "specs/003-escalation-safety-and-breaker-spec.md",
        "specs/004-worker-and-ui-spec.md",
        "specs/005-code-editing-issues-and-sandbox-spec.md",
        "specs/006-autonomous-planner-wiring-and-logs-spec.md",
        "specs/007-cross-project-council-and-flows-spec.md",
        "specs/008-virtual-office-and-flows-ui-spec.md",
        "specs/009-delivery-onboarding-ui-lock-and-logging-spec.md",
        "specs/010-turbo-llama-server-spec.md",
        "specs/011-smart-child-tasks-spec.md",
        "specs/012-fim-infill-and-gpu-telemetry-spec.md",
        "specs/013-configurable-llm-tier-stacks-spec.md",
        "specs/014-worker-roles-skills-and-cosmic-naming-spec.md",
        "specs/015-persona-council-seats-and-playbook-sim-spec.md",
        "specs/016-playbook-studio-ui-and-ab-telemetry-spec.md",
        "specs/017-free-chat-orchestration-and-3d-demo-office-spec.md",
        "specs/018-model-lifecycle-and-affinity-scheduler-spec.md",
        "specs/019-ux-consolidation-and-worker-lifecycle-spec.md",
        "specs/020-visual-audit-and-toolchain-registry-spec.md",
        "specs/021-cloudflare-ai-gateway-and-presets-spec.md",
        "specs/022-branch-worktree-locks-spec.md",
        "specs/023-project-rules-designer-and-role-routing-spec.md",
        "specs/024-task-dag-arch-plan-and-guardrails-spec.md",
        "specs/025-qa-verify-and-post-fix-reaudit-spec.md",
        "specs/026-pr-review-council-and-factory-pipeline-spec.md",
        "specs/027-devops-persona-and-env-discovery-spec.md",
        "specs/028-ephemeral-runtime-environments-spec.md",
        "specs/029-authenticated-playwright-and-boot-handoff-spec.md",
        "specs/030-full-factory-pipeline-and-devops-council-spec.md",
        "specs/031-deferred-scheduling-and-smart-backoff-spec.md",
        "specs/032-ui-discovery-crawler-and-refactor-spec.md",
        "specs/033-managed-local-llm-and-gpu-leases-spec.md",
    )
    for rel_path in required_files:
        path = REPO_ROOT / rel_path
        assert path.is_file(), f"Missing required governance/spec file: {rel_path}"
        assert path.stat().st_size > 0, f"Empty governance/spec file: {rel_path}"
