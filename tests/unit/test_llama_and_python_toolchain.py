"""Unit tests for LlamaServerClient, AST Safety Guard, and PythonToolchainAdapter."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

from agentdev.infrastructure.llm import (
    LlamaServerClient,
    strip_thinking_and_fences,
    strip_thinking_and_outer_fences,
)
from agentdev.infrastructure.toolchains import (
    PythonToolchainAdapter,
    build_python_repo_map,
    verify_docstrings_only_change,
)


def _mock_llm(content: str, *, predicted_tps: float = 18.4) -> LlamaServerClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen2.5-coder-7b"}]})
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5-coder-7b",
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
                "timings": {"predicted_per_second": predicted_tps},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return LlamaServerClient(model="qwen2.5-coder-7b", http_client=client)


def test_strip_thinking_and_fences_helpers() -> None:
    raw = "<think>reasoning</think>\n```python\nx = 1\n```"
    assert strip_thinking_and_fences(raw) == "x = 1"

    md_raw = "<think>ok</think>\n```\n# Title\n\n```python\nprint(1)\n```\n```"
    assert "# Title" in strip_thinking_and_outer_fences(md_raw)


def test_llama_client_health_chat_and_errors() -> None:
    ok_llm = _mock_llm("hello")
    assert ok_llm.check_health() is True
    res = ok_llm.chat("sys", "user")
    assert res.ok is True
    assert res.text == "hello"
    assert res.input_tokens == 120
    assert res.output_tokens == 45
    assert res.tokens_per_sec == 18.4

    def health_fallback(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(503)
        return httpx.Response(200, json={"status": "ok"})

    fb_llm = LlamaServerClient(
        http_client=httpx.Client(transport=httpx.MockTransport(health_fallback))
    )
    assert fb_llm.check_health() is True

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    to_llm = LlamaServerClient(
        timeout_seconds=180.0,
        http_client=httpx.Client(transport=httpx.MockTransport(timeout_handler)),
    )
    to_res = to_llm.chat("sys", "user")
    assert to_res.ok is False
    err_low = (to_res.error or "").lower()
    assert "timeout" in err_low or "timed out" in err_low

    def connect_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    conn_llm = LlamaServerClient(
        http_client=httpx.Client(transport=httpx.MockTransport(connect_handler))
    )
    assert conn_llm.check_health() is False
    conn_res = conn_llm.chat("sys", "user")
    assert conn_res.ok is False
    conn_err = (conn_res.error or "").lower()
    assert "unavailable" in conn_err or "refused" in conn_err


def test_ast_guard_and_repo_map(tmp_path: Path) -> None:
    original = "def add(a: int, b: int) -> int:\n    return a + b\n"
    with_doc = 'def add(a: int, b: int) -> int:\n    """Add two integers."""\n    return a + b\n'
    mutated = 'def add(a: int, b: int) -> int:\n    """Add."""\n    return a - b\n'

    assert verify_docstrings_only_change(original, with_doc) is True
    assert verify_docstrings_only_change(original, mutated) is False
    assert verify_docstrings_only_change(original, "def add(:\n") is False

    src_dir = tmp_path / "src" / "pkg"
    src_dir.mkdir(parents=True)
    (src_dir / "math_ops.py").write_text(
        '"""Math helpers."""\n\nclass Calc:\n    def mul(self, x: int) -> int:\n        return x\n',
        encoding="utf-8",
    )
    repo_map = build_python_repo_map(tmp_path, "src")
    assert "### `src/pkg/math_ops.py`" in repo_map
    assert "`class Calc`" in repo_map
    assert "`def mul(self, x: int) -> int`" in repo_map


def test_python_toolchain_lint_fix_and_docstrings(tmp_path: Path) -> None:
    adapter = PythonToolchainAdapter(python_executable=sys.executable)
    src = tmp_path / "src" / "sample.py"
    src.parent.mkdir(parents=True)
    src.write_text("import os\n\ndef greet(name: str) -> str:\n    return name\n", encoding="utf-8")

    lint_out = adapter.run_lint_fix(tmp_path, "src/sample.py")
    assert lint_out.ok is True
    assert "import os" not in src.read_text(encoding="utf-8")

    clean_again = adapter.run_lint_fix(tmp_path, "src/sample.py")
    assert clean_again.ok is True
    assert clean_again.changed_paths == ()

    doc_llm = _mock_llm("<think>plan</think>\nReturn the greeting string.")
    dry_out = adapter.run_docstrings(tmp_path, "src/sample.py", doc_llm, dry_run=True)
    assert dry_out.ok is True
    assert '"""Return the greeting string."""' not in src.read_text(encoding="utf-8")

    doc_out = adapter.run_docstrings(tmp_path, "src/sample.py", doc_llm)
    assert doc_out.ok is True
    assert '"""Return the greeting string."""' in src.read_text(encoding="utf-8")
    assert verify_docstrings_only_change(
        "def greet(name: str) -> str:\n    return name\n",
        src.read_text(encoding="utf-8"),
    )

    blocked = adapter.run_docstrings(tmp_path, ".env", doc_llm)
    assert blocked.ok is False


def test_python_toolchain_docs_draft_guards(tmp_path: Path) -> None:
    adapter = PythonToolchainAdapter(python_executable=sys.executable)
    src = tmp_path / "src" / "mod.py"
    src.parent.mkdir(parents=True)
    src.write_text("def f() -> int:\n    return 1\n", encoding="utf-8")

    good_llm = _mock_llm("# Module Docs\n\nSimple module returning 1.")
    ok_res = adapter.run_docs_draft(tmp_path, "src/mod.py", "docs/mod.md", good_llm)
    assert ok_res.ok is True
    assert (tmp_path / "docs" / "mod.md").is_file()

    leak_llm = _mock_llm("Stored at C:\\Users\\Will\\secret.txt")
    leak_res = adapter.run_docs_draft(tmp_path, "src/mod.py", "docs/bad.md", leak_llm)
    assert leak_res.ok is False
    assert "absolute path" in leak_res.detail.lower()

    big = tmp_path / "src" / "big.py"
    big.write_text("\n".join("x = 1" for _ in range(401)) + "\n", encoding="utf-8")
    big_res = adapter.run_docs_draft(tmp_path, "src/big.py", "docs/big.md", good_llm)
    assert big_res.ok is False
    assert "8k" in big_res.detail.lower()


def test_python_toolchain_coverage_tests_pass_and_rollback(tmp_path: Path) -> None:
    adapter = PythonToolchainAdapter(python_executable=sys.executable)
    pkg = tmp_path / "demo_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "calc.py").write_text(
        '"""Calc."""\n\n\ndef add(a: int, b: int) -> int:\n    """Add."""\n    return a + b\n',
        encoding="utf-8",
    )
    seed_test = tmp_path / "tests" / "unit" / "test_seed.py"
    seed_test.parent.mkdir(parents=True)
    seed_test.write_text(
        '"""Seed test importing module without calling add."""\n\n'
        "import demo_pkg.calc  # noqa: F401\n\n\n"
        "def test_seed() -> None:\n    assert True\n",
        encoding="utf-8",
    )

    bad_test_llm = _mock_llm(
        '"""Bad test."""\n\nfrom demo_pkg.calc import add\n\n\n'
        "def test_add() -> None:\n    assert add(1, 2) == 99\n"
    )
    bad_res = adapter.run_coverage_tests(tmp_path, "demo_pkg/calc.py", bad_test_llm)
    assert bad_res.ok is False
    assert not (tmp_path / "tests" / "unit" / "test_auto_calc.py").exists()

    good_test_llm = _mock_llm(
        '"""Auto test."""\n\nfrom demo_pkg.calc import add\n\n\n'
        "def test_add() -> None:\n    assert add(1, 2) == 3\n"
    )
    good_res = adapter.run_coverage_tests(tmp_path, "demo_pkg/calc.py", good_test_llm)
    assert good_res.ok is True, good_res.detail
    assert (tmp_path / "tests" / "unit" / "test_auto_calc.py").is_file()
    assert not (tmp_path / ".agentdev_cov.json").exists()
