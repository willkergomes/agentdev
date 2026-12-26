"""Deterministic Tier 0 cross-project context packer (fits 8K local models)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from agentdev.domain.council import ProjectContextPack
from agentdev.infrastructure.toolchains.ast_guard import build_python_repo_map

_SKIP_DIRS = frozenset({".venv", "__pycache__", "_vendor", ".git", "node_modules"})
_MAX_IMPORT_HITS = 25


def _read_truncated(path: Path, max_chars: int) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="ignore").strip()
    except OSError:
        return ""
    if len(text) > max_chars:
        return text[: max_chars - 16] + "\n...[truncated]"
    return text


def _read_pyproject_metadata(
    repo_root: Path,
    fallback_slug: str,
) -> tuple[str, str, tuple[str, ...]]:
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        return fallback_slug, "0.0.0", ()
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError):
        return fallback_slug, "0.0.0", ()
    proj = data.get("project", {}) if isinstance(data, dict) else {}
    name = str(proj.get("name") or fallback_slug)
    version = str(proj.get("version") or "0.0.0")
    raw_deps = proj.get("dependencies", [])
    deps = tuple(str(d) for d in raw_deps[:20]) if isinstance(raw_deps, list) else ()
    return name, version, deps


def _scan_consumer_imports(repo_root: Path, subject_package: str) -> tuple[str, ...]:
    pkg_norm = subject_package.strip().lower().replace("-", "_")
    if not pkg_norm:
        return ()
    tokens = {pkg_norm}
    if "_" in pkg_norm:
        tokens.add(pkg_norm.split("_")[-1])
    pattern = re.compile(
        r"^\s*(?:from|import)\s+(?:[A-Za-z0-9_.]*\.)?(?:"
        + "|".join(re.escape(t) for t in sorted(tokens, key=len, reverse=True))
        + r")\b",
        flags=re.MULTILINE,
    )
    hits: list[str] = []
    for sub in ("src", "scripts"):
        root = repo_root / sub
        if not root.is_dir():
            continue
        for py_file in sorted(root.rglob("*.py")):
            if any(part in _SKIP_DIRS for part in py_file.parts):
                continue
            try:
                content = py_file.read_text(encoding="utf-8-sig", errors="ignore")
            except OSError:
                continue
            if pattern.search(content):
                hits.append(py_file.relative_to(repo_root).as_posix())
                if len(hits) >= _MAX_IMPORT_HITS:
                    return tuple(hits)
    return tuple(hits)


class CrossProjectContextPacker:
    """Extracts compact, deterministic context packs for cross-project Persona Councils."""

    def pack(
        self,
        repo_root: Path,
        *,
        project_slug: str,
        subject_package: str | None = None,
        max_doc_chars: int = 1200,
    ) -> ProjectContextPack:
        """Build a `ProjectContextPack` capped to fit easily inside an 8K context window."""
        resolved = repo_root.resolve()
        pkg_name, version, deps = _read_pyproject_metadata(resolved, project_slug)
        sync_summary = _read_truncated(resolved / "docs" / "SYNC_CONTEXT.md", max_doc_chars)
        roadmap_summary = _read_truncated(resolved / "docs" / "ROADMAP.md", max_doc_chars)

        symbols = ""
        if (resolved / "src").is_dir():
            symbols = build_python_repo_map(resolved, scope="src")
            if len(symbols) > 1800:
                symbols = symbols[:1782] + "\n...[truncated]"

        consumer_imports = (
            _scan_consumer_imports(resolved, subject_package) if subject_package else ()
        )
        return ProjectContextPack(
            project_slug=project_slug,
            package_name=pkg_name,
            version=version,
            dependencies=deps,
            sync_summary=sync_summary,
            roadmap_summary=roadmap_summary,
            public_symbols=symbols,
            consumer_imports=consumer_imports,
        )
