"""Deterministic AST Safety Guard, docstring wrapping/injection, and repo-map helpers."""

from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

from agentdev.domain.policies import MAX_LOCAL_FILE_LINES

_DOCSTRING_CONTAINERS = (
    ast.Module,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
)
_TRIPLE_QUOTE_RE = re.compile(r'^("""|\'\'\')|("""|\'\'\')$')


def _strip_docstrings(node: ast.AST) -> None:
    """Recursively strip docstring nodes from AST containers."""
    for child in ast.walk(node):
        if isinstance(child, _DOCSTRING_CONTAINERS) and child.body:
            first = child.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                child.body = child.body[1:]


def ast_logic_signature(source: str) -> str:
    """Return a normalized AST dump ignoring docstrings and source line positions."""
    tree = ast.parse(source)
    _strip_docstrings(tree)
    return ast.dump(tree, include_attributes=False)


def verify_docstrings_only_change(original: str, updated: str) -> bool:
    """Return True only if `updated` compiles and has identical AST logic to `original`."""
    try:
        return ast_logic_signature(original) == ast_logic_signature(updated)
    except SyntaxError:
        return False


def format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Format a compact function or method signature via `ast.unparse`."""
    args = ast.unparse(node.args)
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix}{node.name}({args}){ret}"


def collect_undocumented_functions(
    source: str,
    *,
    max_lines: int = MAX_LOCAL_FILE_LINES,
    allowed_symbols: frozenset[str] | None = None,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Return undocumented functions within `max_lines`, sorted bottom-up."""
    tree = ast.parse(source)
    targets: list[ast.FunctionDef | ast.AsyncFunctionDef] = []

    def _visit(nodes: list[ast.stmt], enclosing_class: str | None) -> None:
        for stmt in nodes:
            if isinstance(stmt, ast.ClassDef):
                _visit(stmt.body, stmt.name)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                in_scope = allowed_symbols is None or (
                    stmt.name in allowed_symbols
                    or (enclosing_class is not None and enclosing_class in allowed_symbols)
                )
                if (
                    in_scope
                    and not ast.get_docstring(stmt)
                    and stmt.end_lineno is not None
                    and (stmt.end_lineno - stmt.lineno + 1) <= max_lines
                ):
                    targets.append(stmt)
                _visit(stmt.body, enclosing_class)

    _visit(tree.body, None)
    targets.sort(key=lambda n: n.lineno, reverse=True)
    return targets


def _wrap_docstring_lines(lines: list[str], max_width: int) -> list[str]:
    wrapped: list[str] = []
    for raw in lines:
        if not raw.strip():
            wrapped.append("")
            continue
        leading_spaces = len(raw) - len(raw.lstrip(" "))
        prefix = " " * leading_spaces
        content = raw.strip()
        if leading_spaces + len(content) <= max_width:
            wrapped.append(f"{prefix}{content}")
            continue
        avail = max(40, max_width - leading_spaces)
        chunks = textwrap.wrap(
            content,
            width=avail,
            break_long_words=False,
            break_on_hyphens=False,
        )
        for chunk in chunks or [content]:
            wrapped.append(f"{prefix}{chunk}")
    return wrapped


def insert_docstring_in_source(
    source: str,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    docstring_text: str,
    *,
    max_line_length: int = 100,
) -> str:
    """Insert a wrapped triple-quoted docstring preserving original LF/CRLF line endings."""
    nl = "\r\n" if "\r\n" in source else "\n"
    lines = source.splitlines(keepends=True)
    first_stmt = node.body[0]
    indent = " " * first_stmt.col_offset
    clean_doc = _TRIPLE_QUOTE_RE.sub("", docstring_text.strip()).strip()
    if not clean_doc:
        return source

    max_width = max(40, max_line_length - len(indent))
    wrapped_lines = _wrap_docstring_lines(clean_doc.splitlines(), max_width)

    if len(wrapped_lines) == 1 and (len(indent) + 6 + len(wrapped_lines[0])) <= max_line_length:
        doc_block = f'{indent}"""{wrapped_lines[0]}"""{nl}'
    else:
        formatted = [f'{indent}"""{wrapped_lines[0]}{nl}']
        for dl in wrapped_lines[1:]:
            formatted.append(f"{indent}{dl}{nl}" if dl.strip() else nl)
        formatted.append(f'{indent}"""{nl}')
        doc_block = "".join(formatted)

    insert_idx = first_stmt.lineno - 1
    return "".join(lines[:insert_idx] + [doc_block] + lines[insert_idx:])


def _first_doc_line(
    node: ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
) -> str:
    doc = ast.get_docstring(node, clean=True)
    return doc.splitlines()[0].strip() if doc else ""


def _summarize_module(py_file: Path, root: Path) -> str:
    rel = py_file.relative_to(root).as_posix()
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        return f"### `{rel}`\n- (parse error: {exc})\n"

    lines = [f"### `{rel}`"]
    mod_doc = _first_doc_line(tree)
    if mod_doc:
        lines.append(f"> {mod_doc}")

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            doc = _first_doc_line(node)
            suffix = f" — {doc}" if doc else ""
            lines.append(f"- `class {node.name}`{suffix}")
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    mdoc = _first_doc_line(item)
                    msuf = f" — {mdoc}" if mdoc else ""
                    lines.append(f"  - `{format_signature(item)}`{msuf}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = _first_doc_line(node)
            suffix = f" — {doc}" if doc else ""
            lines.append(f"- `{format_signature(node)}`{suffix}")

    if len(lines) == 1:
        lines.append("- (no top-level classes or functions)")
    return "\n".join(lines) + "\n"


def build_python_repo_map(worktree: Path, scope: str = "src") -> str:
    """Build a deterministic AST structural map of Python modules inside `scope`."""
    root = worktree.resolve()
    scope_dir = (root / scope).resolve()
    if not scope_dir.is_dir():
        return f"# Repo Map (`{scope}`)\n\n(directory not found)\n"

    py_files = sorted(p for p in scope_dir.rglob("*.py") if "__pycache__" not in p.parts)
    sections = [_summarize_module(p, root) for p in py_files]
    return "\n".join([f"# Repo Map (`{scope}`)", "", *sections]).rstrip() + "\n"
