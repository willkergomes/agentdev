"""Extracted `pytest-cov` gap discovery and unit test generation helper."""

from __future__ import annotations

import ast
import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from agentdev.domain.policies import ProtectedPathPolicy
from agentdev.infrastructure.llm import (
    DEFAULT_UNATTENDED_MAX_TOKENS,
    LlamaServerClient,
    LlmInvocationResult,
    compile_toolchain_prompt,
    strip_thinking_and_fences,
)


def _run_py(
    args: Sequence[str],
    cwd: Path,
    python_exe: str,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [python_exe, *args],
        cwd=str(cwd),
        env=env,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )


def execute_coverage_tests(
    *,
    worktree: Path,
    target_rel: str,
    llm: LlamaServerClient,
    python_executable: str,
    path_policy: ProtectedPathPolicy,
    sanitized_env: dict[str, str],
    allowed_symbols: frozenset[str] | None = None,
    rules_context: str = "",
    max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
) -> tuple[bool, str, tuple[Path, ...], tuple[LlmInvocationResult, ...]]:
    """Discover uncovered functions via `pytest-cov` and generate verified unit tests."""
    try:
        target = path_policy.validate_read(worktree, target_rel)
    except ValueError as exc:
        return False, str(exc), (), ()

    if not target.is_file() or target.suffix != ".py":
        return False, f"Invalid Python file: {target_rel}", (), ()

    wt_resolved = worktree.resolve()
    cov_target = target.parent.relative_to(wt_resolved).as_posix() or "."
    cov_json = wt_resolved / ".agentdev_cov.json"
    try:
        cov_res = _run_py(
            [
                "-m",
                "pytest",
                f"--cov={cov_target}",
                f"--cov-report=json:{cov_json.as_posix()}",
                "-q",
            ],
            wt_resolved,
            python_executable,
            sanitized_env,
        )
        if not cov_json.is_file():
            detail = (cov_res.stdout + cov_res.stderr).strip()
            return False, f"pytest-cov failed: {detail}", (), ()

        cov_data = json.loads(cov_json.read_text(encoding="utf-8-sig"))
        missing_lines: set[int] = set()
        target_resolved = target.resolve()
        for raw_file, info in cov_data.get("files", {}).items():
            raw_path = Path(raw_file)
            candidate = (
                raw_path.resolve()
                if raw_path.is_absolute()
                else (wt_resolved / raw_path).resolve()
            )
            if candidate == target_resolved:
                missing_lines = {int(n) for n in info.get("missing_lines", [])}
                break

        if not missing_lines:
            return True, f"100% coverage on {target_rel}.", (), ()

        source_text = target.read_text(encoding="utf-8")
        tree = ast.parse(source_text)
        uncovered: list[str] = []
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.end_lineno is not None
                and (allowed_symbols is None or node.name in allowed_symbols)
            ):
                node_lines = set(range(node.lineno, node.end_lineno + 1)) & missing_lines
                if node_lines:
                    uncovered.append(f"{node.name} (lines {sorted(node_lines)})")
        if not uncovered:
            return True, f"No uncovered functions in {target_rel}.", (), ()

        compiled_sys, compiled_user, _ = compile_toolchain_prompt(
            role_id="coverage-tests",
            system_preamble=(
                "You are a QA engineer specializing in pytest. Return ONLY valid self-contained "
                "Python unit test code covering the uncovered functions listed."
            ),
            rules_context=rules_context,
            dynamic_context=f"Target file ({target_rel}):\n```python\n{source_text}\n```",
            user_prompt=f"Uncovered functions: {', '.join(uncovered)}",
        )
        llm_res = llm.chat(compiled_sys, compiled_user, max_tokens=max_tokens)
        if not llm_res.ok:
            return False, llm_res.error or "LLM call failed", (), (llm_res,)

        test_code = strip_thinking_and_fences(llm_res.text)
        try:
            ast.parse(test_code)
        except SyntaxError as exc:
            return False, f"Generated test has syntax error: {exc}", (), (llm_res,)

        if allowed_symbols:
            raw_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", sorted(allowed_symbols)[0]).strip("_")
            sym_slug = (raw_slug or "chunk")[:24]
            test_name = f"test_auto_{target.stem}_{sym_slug}.py"
        else:
            test_name = f"test_auto_{target.stem}.py"
        test_file = wt_resolved / "tests" / "unit" / test_name
        test_file.parent.mkdir(parents=True, exist_ok=True)
        test_file.write_text(test_code + "\n", encoding="utf-8", newline="\n")

        _run_py(
            ["-m", "ruff", "check", "--fix", str(test_file)],
            wt_resolved,
            python_executable,
            sanitized_env,
        )
        ruff_res = _run_py(
            ["-m", "ruff", "check", str(test_file)],
            wt_resolved,
            python_executable,
            sanitized_env,
        )
        pytest_res = _run_py(
            ["-m", "pytest", str(test_file), "-q"],
            wt_resolved,
            python_executable,
            sanitized_env,
        )
        if ruff_res.returncode != 0 or pytest_res.returncode != 0:
            test_file.unlink(missing_ok=True)
            detail = (
                f"Ruff: {ruff_res.stdout}{ruff_res.stderr} | "
                f"Pytest: {pytest_res.stdout}{pytest_res.stderr}"
            ).strip()
            return (
                False,
                f"Generated test failed gate and was rolled back: {detail}",
                (),
                (llm_res,),
            )

        rel_test = test_file.relative_to(wt_resolved).as_posix()
        return True, f"Verified coverage test kept at {rel_test}.", (test_file,), (llm_res,)
    finally:
        cov_json.unlink(missing_ok=True)
