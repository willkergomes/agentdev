"""Unit tests for pure domain models and ProtectedPathPolicy."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentdev.domain import (
    MAX_LOCAL_FILE_LINES,
    MAX_MODULE_LINES,
    PROTECTED_BRANCHES,
    FailureCategory,
    ProtectedPathPolicy,
    RunLimits,
    TaskState,
    TierLevel,
)


def test_tier_level_ordering() -> None:
    assert TierLevel.DETERMINISTIC < TierLevel.LOCAL < TierLevel.CLOUD_FREE < TierLevel.FRONTIER
    assert int(TierLevel.DETERMINISTIC) == 0
    assert int(TierLevel.FRONTIER) == 3


def test_task_state_and_failure_category_values() -> None:
    assert TaskState.BLOCKED_HUMAN.value == "BLOCKED_HUMAN"
    assert TaskState.WAITING_SUBTASKS.value == "WAITING_SUBTASKS"
    assert FailureCategory.INFRA_TRANSIENT.value == "INFRA_TRANSIENT"
    assert FailureCategory.CAPACITY_SCOPE.value == "CAPACITY_SCOPE"
    assert {"main", "master", "production", "develop"} <= PROTECTED_BRANCHES
    assert MAX_MODULE_LINES == 450
    assert MAX_LOCAL_FILE_LINES == 400


def test_run_limits_defaults_and_validation() -> None:
    limits = RunLimits()
    assert limits.max_subtask_depth == 2
    assert limits.max_retries_per_tier == 2
    assert limits.max_cost_micro_usd == 0

    with pytest.raises(ValueError, match="max_subtask_depth"):
        RunLimits(max_subtask_depth=-1)
    with pytest.raises(ValueError, match="max_retries_per_tier"):
        RunLimits(max_retries_per_tier=0)
    with pytest.raises(ValueError, match="max_tasks_per_run"):
        RunLimits(max_tasks_per_run=0)
    with pytest.raises(ValueError, match="max_wall_minutes"):
        RunLimits(max_wall_minutes=0)
    with pytest.raises(ValueError, match="max_consecutive_failures"):
        RunLimits(max_consecutive_failures=0)
    with pytest.raises(ValueError, match="max_cost_micro_usd"):
        RunLimits(max_cost_micro_usd=-10)


def test_protected_path_policy_allows_valid_repo_files(tmp_path: Path) -> None:
    policy = ProtectedPathPolicy()
    target = tmp_path / "src" / "example.py"
    target.parent.mkdir(parents=True)
    target.write_text("x = 1\n", encoding="utf-8")

    assert policy.validate_read(tmp_path, "src/example.py") == target.resolve()
    assert policy.validate_write(tmp_path, "src/example.py") == target.resolve()


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        ".",
        "../outside.py",
        "src/../../outside.py",
        ".git/config",
        ".env",
        ".env.local",
        "certs/server.pem",
        "keys/id.key",
        "docs/vault/old_plan.md",
    ],
)
def test_protected_path_policy_blocks_read_and_write(tmp_path: Path, bad_path: str) -> None:
    policy = ProtectedPathPolicy()
    with pytest.raises(ValueError):
        policy.validate_read(tmp_path, bad_path)
    with pytest.raises(ValueError):
        policy.validate_write(tmp_path, bad_path)


def test_protected_path_policy_blocks_escape_by_absolute_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")

    policy = ProtectedPathPolicy()
    with pytest.raises(ValueError, match="escapes repository root"):
        policy.validate_read(repo, str(outside))


@pytest.mark.parametrize(
    "protected_write",
    [
        "alembic/versions/0001_initial.py",
        ".github/workflows/ci.yml",
    ],
)
def test_protected_path_policy_write_protection_flag(tmp_path: Path, protected_write: str) -> None:
    policy = ProtectedPathPolicy()
    with pytest.raises(ValueError, match="Protected"):
        policy.validate_write(tmp_path, protected_write)

    resolved = policy.validate_write(tmp_path, protected_write, allow_protected=True)
    assert resolved == (tmp_path / protected_write).resolve()
