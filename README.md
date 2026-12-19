# Testmate

Enterprise multi-agent test automation suite orchestrated by a plain-code LangGraph manager.

> Current status: **Stage 1 complete** (Manager, typed Pydantic contracts, SQLite run log, timeline CLI, and LangSmith tracing — no AI yet).

## Folder Layout (Stage 1)

- `manager/` — Plain-code LangGraph `StateGraph` orchestrator (`workflow.py`), step runner (`runner.py`), retry rules (`retry.py`), inter-step schema validation (`validation.py`), LangSmith tracing config (`tracing.py`), placeholder steps (`steps.py`), and run CLI (`cli.py`).
- `models/` — Shared Pydantic v2 contracts (`contracts.py`) including structured `HandoffNote` items with sources, plus run-log record models (`runlog.py`).
- `runlog/` — Storage interface (`RunLogStore`) and SQLite implementation (`store.py`, cleanly swappable to Postgres later), timeline formatter (`timeline.py`), and timeline CLI (`cli.py`).
- `tests/` — Testmate's own automated tests.
- `.env.example` — Sample environment configuration (`TESTMATE_DB_PATH`, `TESTMATE_LOG_LEVEL`, `LANGSMITH_*`).
- `requirements.txt` / `requirements-dev.txt` — Pinned dependencies exported from `uv.lock` for `pip` users.

*(Later stages will add `llm/`, `agents/`, `notes/`, `jenkins/`, and `evals/` as needed.)*

## Recreate the Exact Environment

Requires Python 3.11+ (pinned to Python 3.12 in `.python-version`).

### Option A: Using `uv` (recommended)

```bash
cp .env.example .env
uv sync --frozen
```

### Option B: Using `venv` + `pip`

```bash
cp .env.example .env
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e . --no-deps
```

## LangSmith Tracing & Observability

To trace every LangGraph run, step, schema check, and error in LangSmith, set these values in `.env`:

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=<your-langsmith-api-key>
LANGSMITH_PROJECT=testmate
```

When `LANGSMITH_TRACING=false` (default) or `LANGSMITH_API_KEY` is empty, Testmate runs completely locally using SQLite with zero remote calls.

## How to Run Stage 1

### 1. View the workflow graph (Mermaid)

```bash
uv run testmate-run --show-graph
```

### 2. Run the passing placeholder pipeline (with optional live step progress)

```bash
uv run testmate-run --repo-ref main --watch
```

### 3. Prove schema checks & timeline failure detection

Make `review_tests` fail on purpose with a schema error (also supports `--fail-mode handoff` and `--fail-mode runtime`):

```bash
uv run testmate-run --repo-ref main --fail-step review_tests --fail-mode schema --watch
```

### 4. Inspect any run as a timeline or JSON

```bash
uv run testmate-timeline --list
uv run testmate-timeline <run_id>
uv run testmate-timeline <run_id> --verbose
uv run testmate-timeline <run_id> --json
```

### 5. Run tests and lint checks

```bash
uv run pytest -v
uv run ruff check .
```
