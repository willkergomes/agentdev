"""Deterministic AST auto-splitter breaking large files into bounded subtasks."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import TaskORM


@dataclass(frozen=True)
class SymbolChunk:
    """Contiguous group of top-level Python symbols fitting inside a local context budget."""

    symbols: tuple[str, ...]
    start_line: int
    end_line: int
    line_count: int


def plan_ast_chunks(source: str, *, max_chunk_lines: int = 250) -> list[SymbolChunk]:
    """Partition top-level classes and functions into balanced chunks `<= max_chunk_lines`."""
    tree = ast.parse(source)
    items: list[tuple[str, int, int]] = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            end_line = node.end_lineno if node.end_lineno is not None else node.lineno
            items.append((node.name, node.lineno, end_line))

    if not items:
        return []

    chunks: list[SymbolChunk] = []
    cur_symbols: list[str] = []
    cur_start = items[0][1]
    cur_end = items[0][2]

    for name, start, end in items:
        projected = end - cur_start + 1
        if cur_symbols and projected > max_chunk_lines:
            chunks.append(
                SymbolChunk(
                    symbols=tuple(cur_symbols),
                    start_line=cur_start,
                    end_line=cur_end,
                    line_count=cur_end - cur_start + 1,
                )
            )
            cur_symbols = [name]
            cur_start = start
            cur_end = end
        else:
            cur_symbols.append(name)
            cur_end = end

    if cur_symbols:
        chunks.append(
            SymbolChunk(
                symbols=tuple(cur_symbols),
                start_line=cur_start,
                end_line=cur_end,
                line_count=cur_end - cur_start + 1,
            )
        )
    return chunks


def split_task_into_subtasks(
    session: Session,
    task: TaskORM,
    source: str,
    *,
    max_subtask_depth: int = 2,
    max_chunk_lines: int = 250,
) -> list[TaskORM]:
    """Split `task` into READY child subtasks when depth allows and >= 2 AST chunks exist."""
    if task.depth >= max_subtask_depth:
        return []

    try:
        chunks = plan_ast_chunks(source, max_chunk_lines=max_chunk_lines)
    except SyntaxError:
        return []

    if len(chunks) < 2:
        return []

    children: list[TaskORM] = []
    for offset, chunk in enumerate(chunks):
        child = TaskORM(
            goal_id=task.goal_id,
            project_id=task.project_id,
            parent_task_id=task.id,
            depth=task.depth + 1,
            task_type=task.task_type,
            target_path=task.target_path,
            target_symbol=",".join(chunk.symbols),
            line_count=chunk.line_count,
            state=TaskState.READY.value,
            current_tier=task.current_tier,
            priority=task.priority + offset,
        )
        session.add(child)
        children.append(child)

    task.state = TaskState.WAITING_SUBTASKS.value
    session.flush()
    return children
