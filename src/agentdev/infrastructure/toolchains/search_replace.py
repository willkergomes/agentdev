"""Unique `<<<< SEARCH / ==== / >>>> REPLACE` patch engine (no line numbers)."""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agentdev.domain.policies import MAX_LOCAL_FILE_LINES, ProtectedPathPolicy
from agentdev.infrastructure.llm import (
    DEFAULT_UNATTENDED_MAX_TOKENS,
    LlamaServerClient,
    compile_toolchain_prompt,
    strip_thinking_and_outer_fences,
)

_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_BLOCK_RE = re.compile(
    r"<<<<\s*SEARCH\r?\n(.*?)\r?\n====\r?\n(.*?)\r?\n>>>>\s*REPLACE",
    flags=re.DOTALL,
)


class SearchReplaceError(ValueError):
    """Raised when a SEARCH/REPLACE patch is malformed or fails uniqueness checks."""


@dataclass(frozen=True)
class SearchReplaceBlock:
    """Single exact-match replacement block."""

    search: str
    replace: str


def parse_search_replace_blocks(raw_text: str) -> list[SearchReplaceBlock]:
    """Extract ordered `SEARCH/REPLACE` blocks after stripping `<think>` tags."""
    cleaned = _THINK_RE.sub("", raw_text or "").strip()
    matches = _BLOCK_RE.findall(cleaned)
    if not matches:
        raise SearchReplaceError(
            "No valid `<<<< SEARCH / ==== / >>>> REPLACE` blocks found in model output."
        )
    blocks: list[SearchReplaceBlock] = []
    for search_part, replace_part in matches:
        if not search_part:
            raise SearchReplaceError("SEARCH block must not be empty.")
        blocks.append(SearchReplaceBlock(search=search_part, replace=replace_part))
    return blocks


def apply_search_replace(source: str, blocks: Sequence[SearchReplaceBlock]) -> str:
    """Apply blocks atomically, enforcing exact single-match uniqueness per block."""
    if not blocks:
        raise SearchReplaceError("No SEARCH/REPLACE blocks provided.")

    uses_crlf = "\r\n" in source
    current = source.replace("\r\n", "\n")

    for idx, block in enumerate(blocks, start=1):
        search_norm = block.search.replace("\r\n", "\n")
        replace_norm = block.replace.replace("\r\n", "\n")
        occurrences = current.count(search_norm)
        if occurrences == 0:
            raise SearchReplaceError(f"Block #{idx}: SEARCH snippet not found in target file.")
        if occurrences > 1:
            raise SearchReplaceError(
                f"Block #{idx}: SEARCH snippet matched {occurrences} times (must be unique)."
            )
        current = current.replace(search_norm, replace_norm, 1)

    return current.replace("\n", "\r\n") if uses_crlf else current


def execute_code_edit(
    *,
    worktree: Path,
    target_rel: str,
    instruction: str,
    llm: LlamaServerClient,
    python_executable: str,
    path_policy: ProtectedPathPolicy,
    sanitized_env: dict[str, str],
    rules_context: str = "",
    dry_run: bool = False,
    run_pytest: bool = False,
    max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS,
) -> tuple[bool, str, tuple[Path, ...], tuple[object, ...]]:
    """Apply LLM-generated SEARCH/REPLACE edits with AST + ruff (+ optional pytest) rollback."""
    try:
        target = path_policy.validate_write(worktree, target_rel)
    except ValueError as exc:
        return False, str(exc), (), ()

    if not target.is_file() or target.suffix != ".py":
        return False, f"Invalid Python file: {target_rel}", (), ()

    original_bytes = target.read_bytes()
    original_text = target.read_text(encoding="utf-8")
    line_count = len(original_text.splitlines())
    if line_count > MAX_LOCAL_FILE_LINES:
        return (
            False,
            f"Target exceeds local line limit ({line_count} > {MAX_LOCAL_FILE_LINES}).",
            (),
            (),
        )

    compiled_sys, compiled_user, _ = compile_toolchain_prompt(
        role_id="code-edit",
        system_preamble=(
            "You are a staff Python engineer. Return ONLY one or more exact edit blocks using "
            "this exact format (no prose, no line numbers):\n"
            "<<<< SEARCH\n<exact existing lines>\n====\n<replacement lines>\n>>>> REPLACE"
        ),
        rules_context=rules_context,
        dynamic_context=f"File ({target_rel}):\n```python\n{original_text}\n```",
        user_prompt=f"Instruction: {instruction.strip()}",
    )
    res = llm.chat(compiled_sys, compiled_user, max_tokens=max_tokens)
    if not res.ok:
        return False, res.error or "LLM call failed", (), (res,)

    raw_patch = strip_thinking_and_outer_fences(res.text)
    try:
        blocks = parse_search_replace_blocks(raw_patch)
        updated = apply_search_replace(original_text, blocks)
        ast.parse(updated)
    except (SearchReplaceError, SyntaxError) as exc:
        return False, f"Patch rejected: {exc}", (), (res,)

    if dry_run:
        return True, f"Dry-run validated {len(blocks)} SEARCH/REPLACE block(s).", (), (res,)

    target.write_text(updated, encoding="utf-8")
    ruff_res = subprocess.run(
        [python_executable, "-m", "ruff", "check", str(target)],
        cwd=str(worktree),
        env=sanitized_env,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    if ruff_res.returncode != 0:
        target.write_bytes(original_bytes)
        detail = (ruff_res.stdout + ruff_res.stderr).strip()
        return False, f"ruff check failed; rolled back: {detail}", (), (res,)

    if run_pytest:
        pytest_res = subprocess.run(
            [python_executable, "-m", "pytest", "-q"],
            cwd=str(worktree),
            env=sanitized_env,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
        if pytest_res.returncode != 0:
            target.write_bytes(original_bytes)
            detail = (pytest_res.stdout + pytest_res.stderr).strip()
            return False, f"pytest failed; rolled back: {detail}", (), (res,)

    return True, f"Applied {len(blocks)} SEARCH/REPLACE block(s).", (target,), (res,)
