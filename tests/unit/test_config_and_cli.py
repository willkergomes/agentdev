"""Unit tests for config, CLI skeleton, and architecture invariants."""

from __future__ import annotations

import ast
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
    assert "initialized" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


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
