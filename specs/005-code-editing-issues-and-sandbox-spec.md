# Spec 005 — `SEARCH/REPLACE` Code Editing, GitHub Issue Ingestion & Optional Docker Sandbox

**Status:** Planned (`Wave 4B` — target `agentdev v0.4.0`)

## 1. Unique `SEARCH/REPLACE` Patch Engine (`src/agentdev/infrastructure/toolchains/search_replace.py`)

Line-numbered unified diffs are avoided because small local models (`7B–14B`) frequently miscalculate hunk offsets. Targeted code edits (`bugfix`, `refactor`) use unique exact-match blocks:

```text
<<<< SEARCH
old_code_block
====
new_code_block
>>>> REPLACE
```

- `SearchReplaceBlock(search: str, replace: str)` (frozen dataclass).
- `parse_search_replace_blocks(raw_text: str) -> list[SearchReplaceBlock]`:
  - Strips `<think>...</think>` blocks and extracts all `<<<< SEARCH / ==== / >>>> REPLACE` blocks in order.
  - Raises `SearchReplaceError` if no blocks are found or a block is malformed.
- `apply_search_replace(source: str, blocks: Sequence[SearchReplaceBlock]) -> str`:
  - Normalizes `\r\n` to `\n` internally for reliable cross-platform matching, restoring the original file's newline style on output.
  - **Fail-closed uniqueness invariant:** every `SEARCH` block MUST match **exactly once** (`count == 1`). Zero matches or ambiguous (`> 1`) matches raise `SearchReplaceError` and leave the file untouched.
- `PythonToolchainAdapter.run_code_edit(worktree, target_rel, instruction, llm, *, run_pytest=False) -> ToolchainOutcome`:
  - Validates path via `ProtectedPathPolicy.validate_write`.
  - Enforces `<= MAX_LOCAL_FILE_LINES` (`400` lines).
  - Parses and applies patch atomically, checks `ast.parse` + `ruff check` (+ optional `pytest`), and restores original file bytes on any failure.

## 2. Optional GitHub Issue Ingestion (`src/agentdev/infrastructure/git/issues.py`)

- `GitHubIssue(number: int, title: str, body: str, labels: tuple[str, ...], url: str)`.
- `GitHubIssueIngestor`:
  - Fetches open issues matching a label (default `"agentdev"`) via `gh issue list --label <label> --state open --json number,title,body,labels,url` with GitHub REST API fallback (`AGENTDEV_GITHUB_PAT`).
  - **Mandatory Prompt-Injection Gate:** every issue title and body MUST pass `sanitize_for_cloud(..., external_untrusted=True)` (`block_prompt_injection=True`). Rejected issues are skipped and returned in `rejected_issues`; they are NEVER enqueued.
  - Idempotent goal creation keyed by `branch_group_slug = f"issue-{issue.number}"`.

## 3. Optional `DockerSandboxRunner` (`src/agentdev/infrastructure/sandbox.py`)

Implements `CommandRunnerPort` behind a swappable execution boundary:
- `SubprocessCommandRunner`: sanitized default runner for Windows/Linux local setups (strips host API keys/tokens, enforces timeout).
- `DockerSandboxRunner`:
  - `is_available() -> bool`: probes `docker info` cleanly without raising.
  - Executes `docker run --rm --network none --memory 1g --cpus 1.0 -v <cwd>:/workspace -w /workspace <image> <args...>`.
  - Zero host secrets or tokens are mounted or forwarded into the container.

## 4. Runner Integration

- `SingleWorkerRunner._execute_task()` supports `bugfix` and `refactor` tasks dispatched to `PythonToolchainAdapter.run_code_edit()` (storing the edit instruction in `task.target_symbol`).
