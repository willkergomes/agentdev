# DEVELOPMENT_GUIDE.md (`agentdev`)

Developer setup and verification guide (Warm document). For end-user CLI recipes, Mermaid architecture diagrams, and screen-by-screen Streamlit UI instructions, see [`docs/USER_GUIDE.md`](USER_GUIDE.md).

## 1. Local Environment Setup

### Windows (PowerShell 5.1)
Global `python` may not be on `PATH`; use the Python Launcher (`py -3.11`):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### Linux / macOS

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

### Optional UI Extra (Wave 3+)

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[ui,dev]"
```

## 2. Linking `agentkit` Locally (Wave 2+)
Until `wenna-agentkit` is published on PyPI, link your sibling checkout in editable mode during local development:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ..\agentkit
```

Public CI remains self-contained via selective vendoring (`tools/vendor.py`) per `ADR-005`.

## 3. Quality & Security Gates
Run all gates before every commit:

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy src
.\.venv\Scripts\python.exe -m pytest --cov=agentdev --cov-fail-under=80
.\.venv\Scripts\python.exe -m pip_audit
```

## 4. Runtime Directory (`AGENTDEV_HOME`)
By default, `agentdev` stores its SQLite WAL database, logs, and `git worktree`s in `~/.agentdev/`.
Override this location for development or testing via `AGENTDEV_HOME` or `--home PATH`:

```powershell
.\.venv\Scripts\python.exe -m agentdev init --home .tmp-agentdev
.\.venv\Scripts\python.exe -m agentdev status --home .tmp-agentdev
```
