"""Python Tier 0/1 toolchain adapter with AST Safety Guard and rollback."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentdev.domain.policies import MAX_LOCAL_FILE_LINES, ProtectedPathPolicy
from agentdev.infrastructure.llm import (
    DEFAULT_UNATTENDED_MAX_TOKENS,
    LlamaServerClient,
    LlmInvocationResult,
    strip_thinking_and_fences,
    strip_thinking_and_outer_fences,
)

from .ast_guard import (
    build_python_repo_map,
    collect_undocumented_functions,
    format_signature,
    insert_docstring_in_source,
    verify_docstrings_only_change,
)

MAX_DOCS_DRAFT_CHARS = 16_000
_LOCAL_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\|(?<![A-Za-z0-9])[CcDdEe]:/")
_SENSITIVE_ENV_KEYS = frozenset(
    {
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AGENTDEV_GITHUB_PAT",
        "GITHUB_TOKEN",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
    }
)


@dataclass(frozen=True)
class ToolchainOutcome:
    """Outcome of executing a single Tier 0 or Tier 1 toolchain operation."""

    ok: bool
    detail: str
    changed_paths: tuple[Path, ...] = ()
    llm_results: tuple[LlmInvocationResult, ...] = ()


def _sanitized_env(worktree: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SENSITIVE_ENV_KEYS}
    existing_pp = env.get("PYTHONPATH", "").strip()
    wt_str = str(worktree.resolve())
    env["PYTHONPATH"] = f"{wt_str}{os.pathsep}{existing_pp}" if existing_pp else wt_str
    return env


def _run_py(args: Sequence[str], cwd: Path, python_exe: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [python_exe, *args],
        cwd=str(cwd),
        env=_sanitized_env(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )


class PythonToolchainAdapter:
    """Deterministic Tier 0 and local-LLM Tier 1 operations for Python repositories."""

    name: str = "python"

    def __init__(
        self,
        *,
        python_executable: str | None = None,
        path_policy: ProtectedPathPolicy | None = None,
        prompt_language: str = "en",
    ) -> None:
        self._python = python_executable or sys.executable
        self._policy = path_policy or ProtectedPathPolicy()
        self._prompt_language = prompt_language

    def build_repo_map(self, worktree: Path, scope: str = "src") -> str:
        """Return a compact AST structural map for `scope`."""
        return build_python_repo_map(worktree, scope)

    def verify_changes(self, worktree: Path, changed_paths: Sequence[Path]) -> dict[str, Any]:
        """Run `ruff check` over changed Python files."""
        py_paths = [str(p) for p in changed_paths if p.suffix == ".py" and p.exists()]
        if not py_paths:
            return {"passed": True, "gate": "ruff", "detail": "No Python files to verify."}
        res = _run_py(["-m", "ruff", "check", *py_paths], worktree, self._python)
        return {
            "passed": res.returncode == 0,
            "gate": "ruff",
            "exit_code": res.returncode,
            "detail": (res.stdout + res.stderr).strip(),
        }

    def run_lint_fix(self, worktree: Path, target_rel: str) -> ToolchainOutcome:
        """Tier 0 deterministic `ruff check --fix` with rollback on remaining failure."""
        try:
            target = self._policy.validate_write(worktree, target_rel)
        except ValueError as exc:
            return ToolchainOutcome(ok=False, detail=str(exc))

        if not target.is_file() or target.suffix != ".py":
            return ToolchainOutcome(ok=False, detail=f"Invalid Python file: {target_rel}")

        original = target.read_bytes()
        _run_py(["-m", "ruff", "check", "--fix", str(target)], worktree, self._python)
        verify = _run_py(["-m", "ruff", "check", str(target)], worktree, self._python)
        if verify.returncode != 0:
            target.write_bytes(original)
            detail = (verify.stdout + verify.stderr).strip()
            return ToolchainOutcome(ok=False, detail=f"ruff check failed; rolled back: {detail}")

        changed = (target,) if target.read_bytes() != original else ()
        msg = "Lint fixes applied." if changed else "Already lint-clean."
        return ToolchainOutcome(ok=True, detail=msg, changed_paths=changed)

    def run_docstrings(
        self,
        worktree: Path,
        target_rel: str,
        llm: LlamaServerClient,
        *,
        dry_run: bool = False,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
    ) -> ToolchainOutcome:
        """Insert missing docstrings guarded by AST equivalence proof and `ruff check`."""
        try:
            target = self._policy.validate_write(worktree, target_rel)
        except ValueError as exc:
            return ToolchainOutcome(ok=False, detail=str(exc))

        if not target.is_file() or target.suffix != ".py":
            return ToolchainOutcome(ok=False, detail=f"Invalid Python file: {target_rel}")

        original = target.read_text(encoding="utf-8")
        try:
            targets = collect_undocumented_functions(original)
        except SyntaxError as exc:
            return ToolchainOutcome(ok=False, detail=f"Syntax error in source: {exc}")

        if not targets:
            return ToolchainOutcome(ok=True, detail="All functions already documented.")

        updated = original
        applied = 0
        llm_results: list[LlmInvocationResult] = []
        sys_prompt = (
            f"You are a Python engineer. Write ONLY the Google-style docstring body in "
            f"{self._prompt_language} for the function below (no triple quotes, no code)."
        )

        for node in targets:
            snippet = ast.get_source_segment(original, node)
            if not snippet:
                continue
            res = llm.chat(
                sys_prompt,
                f"Signature: {format_signature(node)}\n\n{snippet}",
                max_tokens=max_tokens,
            )
            llm_results.append(res)
            if not res.ok:
                return ToolchainOutcome(
                    ok=False, detail=res.error or "LLM call failed", llm_results=tuple(llm_results)
                )

            doc_text = strip_thinking_and_fences(res.text)
            candidate = insert_docstring_in_source(updated, node, doc_text)
            if not verify_docstrings_only_change(original, candidate):
                continue
            updated = candidate
            applied += 1

        if applied == 0 or updated == original:
            return ToolchainOutcome(
                ok=True,
                detail="No AST-safe docstring changes applied.",
                llm_results=tuple(llm_results),
            )

        if dry_run:
            return ToolchainOutcome(
                ok=True,
                detail=f"Dry-run validated {applied} docstring(s).",
                llm_results=tuple(llm_results),
            )

        target.write_text(updated, encoding="utf-8")
        ruff_res = _run_py(["-m", "ruff", "check", str(target)], worktree, self._python)
        if ruff_res.returncode != 0:
            target.write_text(original, encoding="utf-8")
            detail = (ruff_res.stdout + ruff_res.stderr).strip()
            return ToolchainOutcome(
                ok=False,
                detail=f"ruff check failed; rolled back: {detail}",
                llm_results=tuple(llm_results),
            )

        return ToolchainOutcome(
            ok=True,
            detail=f"Applied {applied} AST-verified docstring(s).",
            changed_paths=(target,),
            llm_results=tuple(llm_results),
        )

    def run_docs_draft(
        self,
        worktree: Path,
        source_rel: str,
        output_rel: str,
        llm: LlamaServerClient,
        *,
        instruction: str = "",
        dry_run: bool = False,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
    ) -> ToolchainOutcome:
        """Draft Markdown documentation from a bounded source file (`<= 400` lines)."""
        try:
            src_path = self._policy.validate_read(worktree, source_rel)
            out_path = self._policy.validate_write(worktree, output_rel)
        except ValueError as exc:
            return ToolchainOutcome(ok=False, detail=str(exc))

        if not src_path.is_file():
            return ToolchainOutcome(ok=False, detail=f"Source file not found: {source_rel}")

        source_text = src_path.read_text(encoding="utf-8")
        line_count = len(source_text.splitlines())
        if line_count > MAX_LOCAL_FILE_LINES or len(source_text) > MAX_DOCS_DRAFT_CHARS:
            return ToolchainOutcome(
                ok=False,
                detail=(
                    f"Source exceeds 8K local limit "
                    f"({line_count} lines / {len(source_text)} chars)."
                ),
            )

        eff_instruction = (
            instruction.strip()
            or f"Write concise technical Markdown documentation in {self._prompt_language}."
        )
        sys_prompt = (
            "You are a technical documentation engineer. Respond only in Markdown, based strictly "
            "on the provided source file. Never output local absolute paths (e.g., C:\\ or D:\\)."
        )
        user_prompt = (
            f"Instruction: {eff_instruction}\n\n"
            f"Source ({source_rel}):\n```\n{source_text}\n```"
        )
        res = llm.chat(sys_prompt, user_prompt, max_tokens=max_tokens)
        if not res.ok:
            return ToolchainOutcome(
                ok=False, detail=res.error or "LLM call failed", llm_results=(res,)
            )

        cleaned = strip_thinking_and_outer_fences(res.text)
        if not cleaned:
            return ToolchainOutcome(
                ok=False, detail="Empty docs-draft output from LLM.", llm_results=(res,)
            )
        if _LOCAL_ABS_PATH_RE.search(cleaned):
            return ToolchainOutcome(
                ok=False,
                detail="Rejected docs-draft containing forbidden local absolute path.",
                llm_results=(res,),
            )

        if dry_run:
            return ToolchainOutcome(
                ok=True,
                detail=f"Dry-run validated docs-draft ({len(cleaned)} chars).",
                llm_results=(res,),
            )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(cleaned + "\n", encoding="utf-8")
        return ToolchainOutcome(
            ok=True,
            detail=f"Wrote docs-draft to {output_rel}.",
            changed_paths=(out_path,),
            llm_results=(res,),
        )

    def run_coverage_tests(
        self,
        worktree: Path,
        target_rel: str,
        llm: LlamaServerClient,
        *,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
    ) -> ToolchainOutcome:
        """Discover uncovered functions via `pytest-cov` and generate verified unit tests."""
        try:
            target = self._policy.validate_read(worktree, target_rel)
        except ValueError as exc:
            return ToolchainOutcome(ok=False, detail=str(exc))

        if not target.is_file() or target.suffix != ".py":
            return ToolchainOutcome(ok=False, detail=f"Invalid Python file: {target_rel}")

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
                self._python,
            )
            if not cov_json.is_file():
                detail = (cov_res.stdout + cov_res.stderr).strip()
                return ToolchainOutcome(ok=False, detail=f"pytest-cov failed: {detail}")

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
                return ToolchainOutcome(ok=True, detail=f"100% coverage on {target_rel}.")

            source_text = target.read_text(encoding="utf-8")
            tree = ast.parse(source_text)
            uncovered: list[str] = []
            for node in ast.walk(tree):
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.end_lineno is not None
                ):
                    node_lines = set(range(node.lineno, node.end_lineno + 1)) & missing_lines
                    if node_lines:
                        uncovered.append(f"{node.name} (lines {sorted(node_lines)})")
            if not uncovered:
                return ToolchainOutcome(ok=True, detail=f"No uncovered functions in {target_rel}.")

            sys_prompt = (
                "You are a QA engineer specializing in pytest. Return ONLY valid self-contained "
                "Python unit test code covering the uncovered functions listed."
            )
            user_prompt = (
                f"Target file ({target_rel}):\n```python\n{source_text}\n```\n\n"
                f"Uncovered functions: {', '.join(uncovered)}"
            )
            llm_res = llm.chat(sys_prompt, user_prompt, max_tokens=max_tokens)
            if not llm_res.ok:
                return ToolchainOutcome(
                    ok=False, detail=llm_res.error or "LLM call failed", llm_results=(llm_res,)
                )

            test_code = strip_thinking_and_fences(llm_res.text)
            try:
                ast.parse(test_code)
            except SyntaxError as exc:
                return ToolchainOutcome(
                    ok=False,
                    detail=f"Generated test has syntax error: {exc}",
                    llm_results=(llm_res,),
                )

            test_file = worktree / "tests" / "unit" / f"test_auto_{target.stem}.py"
            test_file.parent.mkdir(parents=True, exist_ok=True)
            test_file.write_text(test_code + "\n", encoding="utf-8")

            ruff_res = _run_py(["-m", "ruff", "check", str(test_file)], worktree, self._python)
            pytest_res = _run_py(["-m", "pytest", str(test_file), "-q"], worktree, self._python)
            if ruff_res.returncode != 0 or pytest_res.returncode != 0:
                test_file.unlink(missing_ok=True)
                detail = (
                    f"Ruff: {ruff_res.stdout}{ruff_res.stderr} | "
                    f"Pytest: {pytest_res.stdout}{pytest_res.stderr}"
                ).strip()
                return ToolchainOutcome(
                    ok=False,
                    detail=f"Generated test failed gate and was rolled back: {detail}",
                    llm_results=(llm_res,),
                )

            rel_test = test_file.relative_to(worktree).as_posix()
            return ToolchainOutcome(
                ok=True,
                detail=f"Verified coverage test kept at {rel_test}.",
                changed_paths=(test_file,),
                llm_results=(llm_res,),
            )
        finally:
            cov_json.unlink(missing_ok=True)

    def run_code_edit(
        self,
        worktree: Path,
        target_rel: str,
        instruction: str,
        llm: LlamaServerClient,
        *,
        dry_run: bool = False,
        run_pytest: bool = False,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
    ) -> ToolchainOutcome:
        """Apply unique SEARCH/REPLACE code edits with AST/ruff (+ optional pytest) rollback."""
        from .search_replace import execute_code_edit

        ok, detail, changed, raw_llm = execute_code_edit(
            worktree=worktree,
            target_rel=target_rel,
            instruction=instruction,
            llm=llm,
            python_executable=self._python,
            path_policy=self._policy,
            sanitized_env=_sanitized_env(worktree),
            dry_run=dry_run,
            run_pytest=run_pytest,
            max_tokens=max_tokens,
        )
        typed_llm = tuple(r for r in raw_llm if isinstance(r, LlmInvocationResult))
        return ToolchainOutcome(ok=ok, detail=detail, changed_paths=changed, llm_results=typed_llm)
