"""Read-only Tier 0 manifest, README, and import signal extractors for project profiling."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_PY_IMPORT_RE = re.compile(
    r"^\s*(?:import\s+([A-Za-z0-9_.,\s]+)|from\s+([A-Za-z0-9_]+)(?:\.[A-Za-z0-9_]+)*\s+import)",
    flags=re.MULTILINE,
)
_XML_ARTIFACT_RE = re.compile(r"<artifactId>\s*([^<\s]+)\s*</artifactId>")
_GRADLE_NAME_RE = re.compile(r"rootProject\.name\s*=\s*['\"]([^'\"]+)['\"]")
_MD_BADGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_SKIP_DIRS = frozenset({".venv", "venv", "node_modules", ".git", "__pycache__"})

_KNOWN_STACK_LABELS: tuple[tuple[str, str], ...] = (
    ("fastapi", "FastAPI"),
    ("sqlalchemy", "SQLAlchemy"),
    ("alembic", "Alembic"),
    ("streamlit", "Streamlit"),
    ("pydantic", "Pydantic"),
    ("httpx", "httpx"),
    ("pytest", "pytest"),
    ("pytorch", "PyTorch"),
    ("torch", "PyTorch"),
    ("ultralytics", "Ultralytics"),
    ("opencv", "OpenCV"),
    ("cv2", "OpenCV"),
    ("react", "React"),
    ("next", "Next.js"),
    ("spring-boot", "Spring Boot"),
    ("spring", "Spring"),
    ("ruff", "Ruff"),
    ("mypy", "mypy"),
    ("numpy", "NumPy"),
    ("pandas", "Pandas"),
    ("playwright", "Playwright"),
)


@dataclass(frozen=True)
class RepoSignals:
    """Extracted deterministic metadata and dependency tokens from a local repository."""

    toolchain: str
    package_name: str | None
    description: str
    purpose: str
    tech_stack: tuple[str, ...]
    dep_tokens: frozenset[str]
    import_tokens: frozenset[str]
    doc_text: str


def read_text_safe(path: Path, max_chars: int = 8000) -> str:
    """Read UTF-8 (BOM-tolerant) text safely with size cap."""
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")[:max_chars]
    except OSError:
        return ""


def normalize_token(name: str) -> str:
    """Normalize package/slug tokens for cross-repo matching."""
    return re.sub(r"[_.\s]+", "-", name.strip().lower()).strip("-")


def candidate_tokens(slug: str, package_name: str | None) -> set[str]:
    """Return normalized match aliases for a repository slug and package name."""
    tokens: set[str] = set()
    for raw in (slug, package_name):
        if not raw:
            continue
        norm = normalize_token(raw)
        if len(norm) >= 3:
            tokens.add(norm)
        if "-" in norm:
            prefix, suffix = norm.split("-", 1)
            if prefix in {"py", "python", "lib", "app", "pkg"} and len(suffix) >= 4:
                tokens.add(suffix)
    return tokens


def _extract_readme_summary(text: str, max_chars: int = 280) -> str:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("```"):
            if lines:
                break
            continue
        if line.startswith(("[![", "![", "<")):
            continue
        cleaned = _MD_LINK_RE.sub(r"\1", _MD_BADGE_RE.sub("", line)).strip(" -*>|")
        if cleaned:
            lines.append(cleaned)
        if sum(len(x) for x in lines) >= max_chars:
            break
    summary = " ".join(lines).strip()
    return summary[: max_chars - 1].rstrip() + "…" if len(summary) > max_chars else summary


def _extract_dep_name(spec: str) -> str | None:
    cleaned = spec.strip()
    if not cleaned or cleaned.startswith(("#", "-")):
        return None
    m = _DEP_NAME_RE.match(cleaned)
    return normalize_token(m.group(1)) if m else None


def _scan_python_imports(repo_root: Path, max_files: int = 40) -> set[str]:
    found: set[str] = set()
    search_root = repo_root / "src" if (repo_root / "src").is_dir() else repo_root
    count = 0
    for py_file in sorted(search_root.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in py_file.parts):
            continue
        try:
            head = "\n".join(
                py_file.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:60]
            )
        except OSError:
            continue
        for match in _PY_IMPORT_RE.finditer(head):
            if match.group(1):
                for item in match.group(1).split(","):
                    mod = item.strip().split(" as ")[0].split(".")[0]
                    if mod:
                        found.add(normalize_token(mod))
            elif match.group(2):
                found.add(normalize_token(match.group(2)))
        count += 1
        if count >= max_files:
            break
    return found


def collect_repo_signals(repo_root: Path, fallback_toolchain: str = "python") -> RepoSignals:
    """Inspect manifests, Dockerfile, README, and imports read-only (zero worktrees)."""
    toolchain = fallback_toolchain
    toolchain_detected = False
    package_name: str | None = None
    description = ""
    raw_deps: set[str] = set()
    stack: list[str] = []

    def _add(label: str) -> None:
        if label not in stack:
            stack.append(label)

    pyproject = repo_root / "pyproject.toml"
    if pyproject.is_file():
        toolchain, toolchain_detected = "python", True
        _add("Python")
        try:
            data = tomllib.loads(read_text_safe(pyproject, max_chars=24000))
            raw_proj = data.get("project")
            proj: dict[str, object] = raw_proj if isinstance(raw_proj, dict) else {}
            raw_name = proj.get("name")
            if isinstance(raw_name, str) and raw_name.strip():
                package_name = raw_name.strip()
            raw_desc = proj.get("description")
            if isinstance(raw_desc, str) and raw_desc.strip():
                description = raw_desc.strip()
            deps = proj.get("dependencies")
            if isinstance(deps, list):
                for d in deps:
                    if isinstance(d, str) and (n := _extract_dep_name(d)):
                        raw_deps.add(n)
            opt = proj.get("optional-dependencies")
            if isinstance(opt, dict):
                for grp in opt.values():
                    if isinstance(grp, list):
                        for d in grp:
                            if isinstance(d, str) and (n := _extract_dep_name(d)):
                                raw_deps.add(n)
        except tomllib.TOMLDecodeError:
            pass

    for req_name in ("requirements.txt", "requirements-dev.txt"):
        req_path = repo_root / req_name
        if req_path.is_file():
            if not toolchain_detected:
                toolchain, toolchain_detected = "python", True
            _add("Python")
            for line in read_text_safe(req_path).splitlines():
                if n := _extract_dep_name(line):
                    raw_deps.add(n)

    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        if not toolchain_detected:
            toolchain, toolchain_detected = "node", True
        _add("Node.js")
        try:
            parsed = json.loads(read_text_safe(pkg_json))
            if isinstance(parsed, dict):
                if package_name is None and isinstance(parsed.get("name"), str):
                    package_name = parsed["name"].strip()
                if not description and isinstance(parsed.get("description"), str):
                    description = parsed["description"].strip()
                for key in ("dependencies", "devDependencies"):
                    obj = parsed.get(key)
                    if isinstance(obj, dict):
                        for dep in obj:
                            raw_deps.add(normalize_token(str(dep)))
        except ValueError:
            pass

    pom = repo_root / "pom.xml"
    if pom.is_file():
        if not toolchain_detected:
            toolchain, toolchain_detected = "java", True
        _add("Java")
        _add("Maven")
        pom_no_parent = re.sub(
            r"<parent>.*?</parent>", "", read_text_safe(pom, max_chars=16000), flags=re.DOTALL
        )
        artifacts = _XML_ARTIFACT_RE.findall(pom_no_parent)
        if package_name is None and artifacts:
            package_name = artifacts[0]
        for art in artifacts[1:]:
            raw_deps.add(normalize_token(art))

    for gradle_name in ("build.gradle", "build.gradle.kts"):
        g_path = repo_root / gradle_name
        if g_path.is_file():
            if not toolchain_detected:
                toolchain, toolchain_detected = "java", True
            _add("Java")
            _add("Gradle")
            s_name = "settings.gradle.kts" if gradle_name.endswith(".kts") else "settings.gradle"
            if (
                package_name is None
                and (repo_root / s_name).is_file()
                and (m := _GRADLE_NAME_RE.search(read_text_safe(repo_root / s_name)))
            ):
                package_name = m.group(1)

    if (repo_root / "Dockerfile").is_file() or (repo_root / "docker-compose.yml").is_file():
        _add("Docker")

    readme_text = read_text_safe(repo_root / "README.md")
    sync_text = read_text_safe(repo_root / "docs" / "SYNC_CONTEXT.md")
    summary = _extract_readme_summary(readme_text) if readme_text else ""
    if not description:
        description = summary
    purpose = summary or description

    import_tokens = _scan_python_imports(repo_root) if toolchain == "python" else set()
    all_tokens = raw_deps | import_tokens
    for needle, label in _KNOWN_STACK_LABELS:
        if any(needle == tok or needle in tok for tok in all_tokens):
            _add(label)

    return RepoSignals(
        toolchain=toolchain,
        package_name=package_name,
        description=description,
        purpose=purpose,
        tech_stack=tuple(stack),
        dep_tokens=frozenset(raw_deps),
        import_tokens=frozenset(import_tokens),
        doc_text=f"{readme_text}\n{sync_text}".strip().lower(),
    )
