"""Python Tier 0/1 toolchain adapter with AST Safety Guard and byte-exact rollback."""

from __future__ import annotations

import ast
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
    compile_toolchain_prompt,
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
from .context_digest import execute_context_digest
from .coverage_runner import execute_coverage_tests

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
        "CF_AI_GATEWAY_TOKEN",
    }
)


@dataclass(frozen=True)
class ToolchainOutcome:
    """Outcome of executing a single Tier 0 or Tier 1 toolchain operation."""

    ok: bool
    detail: str
    changed_paths: tuple[Path, ...] = ()
    llm_results: tuple[LlmInvocationResult, ...] = ()


def detect_project_venv_python(repo_path: Path) -> str | None:
    """Detect a target repository's local `.venv` Python executable if present."""
    for rel in (Path(".venv/Scripts/python.exe"), Path(".venv/bin/python")):
        candidate = (repo_path / rel).resolve()
        if candidate.is_file():
            return str(candidate)
    return None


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

    def run_context(
        self,
        worktree: Path,
        output_rel: str = "docs/.local_context_digest.md",
        *,
        scope: str = "src",
        dry_run: bool = False,
    ) -> ToolchainOutcome:
        """Generate a deterministic Markdown repository context digest (Tier 0)."""
        ok, detail, changed = execute_context_digest(
            worktree=worktree,
            output_rel=output_rel,
            path_policy=self._policy,
            scope=scope,
            dry_run=dry_run,
        )
        return ToolchainOutcome(ok=ok, detail=detail, changed_paths=changed)

    def run_lint_fix(self, worktree: Path, target_rel: str) -> ToolchainOutcome:
        """Tier 0 deterministic `ruff check --fix` with byte-exact rollback on failure."""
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
        allowed_symbols: frozenset[str] | None = None,
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
        use_fim: bool | None = None,
    ) -> ToolchainOutcome:
        """Insert wrapped docstrings guarded by AST equivalence proof and byte-exact rollback."""
        try:
            target = self._policy.validate_write(worktree, target_rel)
        except ValueError as exc:
            return ToolchainOutcome(ok=False, detail=str(exc))

        if not target.is_file() or target.suffix != ".py":
            return ToolchainOutcome(ok=False, detail=f"Invalid Python file: {target_rel}")

        original_bytes = target.read_bytes()
        original = original_bytes.decode("utf-8")
        try:
            targets = collect_undocumented_functions(original, allowed_symbols=allowed_symbols)
        except SyntaxError as exc:
            return ToolchainOutcome(ok=False, detail=f"Syntax error in source: {exc}")

        if not targets:
            return ToolchainOutcome(ok=True, detail="All functions already documented.")

        updated = original
        applied = 0
        llm_results: list[LlmInvocationResult] = []
        sys_prompt = (
            f"You are a Python engineer. Write ONLY the Google-style docstring body in "
            f"{self._prompt_language} for the function below (no triple quotes, no code, "
            "keep lines under 90 characters)."
        )

        eff_fim = (
            (os.environ.get("AGENTDEV_USE_FIM", "").strip() == "1")
            if use_fim is None
            else bool(use_fim)
        )
        for node in targets:
            snippet = ast.get_source_segment(original, node)
            if not snippet:
                continue
            res: LlmInvocationResult | None = None
            if eff_fim:
                indent = " " * (node.col_offset + 4)
                prefix = f"def {format_signature(node)}:\n{indent}\"\"\""
                body_lines = snippet.splitlines()[1:]
                suffix = '"""\n' + "\n".join(body_lines)
                fim_res = llm.infill(
                    prefix,
                    suffix,
                    max_tokens=256,
                    stop=('"""', "\n\ndef ", "\n\nclass "),
                )
                if fim_res.ok and fim_res.text.strip():
                    res = fim_res
            if res is None:
                compiled_sys, compiled_user, _ = compile_toolchain_prompt(
                    role_id="docstrings",
                    system_preamble=sys_prompt,
                    user_prompt=f"Signature: {format_signature(node)}\n\n{snippet}",
                )
                res = llm.chat(
                    compiled_sys,
                    compiled_user,
                    max_tokens=max_tokens,
                    stop=("\n```", "\n\ndef ", "\n\nclass "),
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

        target.write_text(updated, encoding="utf-8", newline="")
        ruff_res = _run_py(["-m", "ruff", "check", str(target)], worktree, self._python)
        if ruff_res.returncode != 0:
            target.write_bytes(original_bytes)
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
        rules_context: str = "",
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
        compiled_sys, compiled_user, _ = compile_toolchain_prompt(
            role_id="docs-draft",
            system_preamble=(
                "You are a technical documentation engineer. Respond only in Markdown, based "
                "strictly on the provided source file. Never output local absolute paths "
                "(e.g., C:\\ or D:\\)."
            ),
            rules_context=rules_context,
            dynamic_context=f"Source ({source_rel}):\n```\n{source_text}\n```",
            user_prompt=f"Instruction: {eff_instruction}",
        )
        res = llm.chat(compiled_sys, compiled_user, max_tokens=max_tokens)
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
        out_path.write_text(cleaned + "\n", encoding="utf-8", newline="\n")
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
        allowed_symbols: frozenset[str] | None = None,
        rules_context: str = "",
        max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
    ) -> ToolchainOutcome:
        """Discover uncovered functions via `pytest-cov` and generate verified unit tests."""
        ok, detail, changed, llm_res = execute_coverage_tests(
            worktree=worktree,
            target_rel=target_rel,
            llm=llm,
            python_executable=self._python,
            path_policy=self._policy,
            sanitized_env=_sanitized_env(worktree),
            allowed_symbols=allowed_symbols,
            rules_context=rules_context,
            max_tokens=max_tokens,
        )
        return ToolchainOutcome(ok=ok, detail=detail, changed_paths=changed, llm_results=llm_res)

    def run_code_edit(
        self,
        worktree: Path,
        target_rel: str,
        instruction: str,
        llm: LlamaServerClient,
        *,
        rules_context: str = "",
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
            rules_context=rules_context,
            dry_run=dry_run,
            run_pytest=run_pytest,
            max_tokens=max_tokens,
        )
        typed_llm = tuple(r for r in raw_llm if isinstance(r, LlmInvocationResult))
        return ToolchainOutcome(ok=ok, detail=detail, changed_paths=changed, llm_results=typed_llm)
