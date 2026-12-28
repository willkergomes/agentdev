"""Language-specific toolchain adapters (Python first)."""

from __future__ import annotations

from .ast_guard import (
    ast_logic_signature,
    build_python_repo_map,
    collect_undocumented_functions,
    insert_docstring_in_source,
    verify_docstrings_only_change,
)
from .python_toolchain import (
    PythonToolchainAdapter,
    ToolchainOutcome,
    detect_project_venv_python,
)
from .registry import ToolchainRegistry, UnsupportedToolchainError
from .search_replace import (
    SearchReplaceBlock,
    SearchReplaceError,
    apply_search_replace,
    parse_search_replace_blocks,
)

__all__ = [
    "PythonToolchainAdapter",
    "SearchReplaceBlock",
    "SearchReplaceError",
    "ToolchainOutcome",
    "ToolchainRegistry",
    "UnsupportedToolchainError",
    "apply_search_replace",
    "ast_logic_signature",
    "build_python_repo_map",
    "collect_undocumented_functions",
    "detect_project_venv_python",
    "insert_docstring_in_source",
    "parse_search_replace_blocks",
    "verify_docstrings_only_change",
]
