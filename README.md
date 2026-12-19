# Testmate

Enterprise multi-agent test automation suite orchestrated by a plain-code LangGraph manager.

> Current status: **Stage 2 complete** (LangGraph manager, SQLite run log, LangSmith tracing & Studio, single LLM interface, Markdown notes, and standalone Test Writer specialist).

## Folder Layout

- `manager/` — Plain-code LangGraph `StateGraph` orchestrator (`workflow.py`), step runner (`runner.py`), retry rules (`retry.py`), inter-step schema validation (`validation.py`), LangSmith tracing config (`tracing.py`), LangGraph Studio entrypoint (`studio.py`), read-only note loader (`notes.py`), Stage 2 test writer runner (`test_writer_step.py`), placeholder steps (`steps.py`), and CLIs (`cli.py`, `write_tests_cli.py`).
- `agents/` — One file per specialist holding only its prompt and typed input/output models: `test_writer.py`, `test_reviewer.py`, `failure_analyst.py`, `report_writer.py` (currently `test_writer.py` is wired into Stage 2; the other three will be wired in Stages 3 and 5).
- `llm/` — Single `LLMClient` interface (`base.py`), env-driven config/factory (`config.py`), and adapters for OpenAI/OpenAI-compatible internal models (`openai_adapter.py`), Anthropic (`anthropic_adapter.py`), and Gemini (`gemini_adapter.py`).
- `notes/` — Human-maintained Markdown memory notes (`test_conventions.md`, `app_layout.md`, `known_flaky_tests.md`, `past_mistakes.md`). Agents only read these files.
- `models/` — Shared Pydantic v2 contracts (`contracts.py`) including structured `HandoffNote` items with sources, plus run-log record models (`runlog.py`).
- `runlog/` — Storage interface (`RunLogStore`) and SQLite implementation (`store.py`, cleanly swappable to Postgres later), timeline formatter (`timeline.py`), and timeline CLI (`cli.py`).
- `tests/` — Testmate's own automated tests (isolated from `.env` LangSmith tracing via `conftest.py`).
- `langgraph.json` — Local Agent Server config so LangSmith Studio can connect to `manager/studio.py:graph`.
- `.env.example` — Sample environment configuration (`TESTMATE_*`, `LANGSMITH_*`, `LLM_*`).
- `requirements.txt` / `requirements-dev.txt` — Pinned dependencies exported from `uv.lock` for `pip` users.

*(Later stages will add `test_reviewer.py`, `jenkins/`, `failure_analyst.py`, `report_writer.py`, and `evals/` as needed.)*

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

## LangSmith Tracing & Studio

Set these values in `.env` to trace runs in LangSmith:

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=<your-langsmith-api-key>
LANGSMITH_PROJECT=testmate
LANGSMITH_ENDPOINT=https://api.smith.langchain.com  # or eu.api / apac.api / aws.api
```

Open interactively in LangSmith Studio:

```bash
uv run langgraph dev --allow-blocking --studio-url https://aws.smith.langchain.com
```

Submit `{}` for a passing run, or `{"request": {"repo_ref": "main"}, "fault": {"step_name": "review_tests", "mode": "schema"}}` to watch schema failure routing.

## LLM Configuration (Stage 2+)

Configure your provider and models in `.env` (no secrets in code):

```bash
LLM_PROVIDER=openai            # openai (also OpenAI-compatible/internal/Ollama), anthropic, or gemini
LLM_STRONG_MODEL=gpt-4.1       # used by test_writer, test_reviewer, failure_analyst
LLM_CHEAP_MODEL=gpt-4.1-mini   # used by report_writer and easy steps
LLM_API_KEY=<your-api-key>
# LLM_BASE_URL=http://localhost:11434/v1
# LLM_INPUT_COST_PER_1M=0.0
# LLM_OUTPUT_COST_PER_1M=0.0
```

## How to Run Stage 1

```bash
# View the workflow graph (Mermaid)
uv run testmate-run --show-graph

# Run the passing placeholder pipeline with live step output
uv run testmate-run --repo-ref main --watch

# Prove schema checks & timeline failure detection
uv run testmate-run --repo-ref main --fail-step review_tests --fail-mode schema --watch

# Inspect any run as a timeline or JSON
uv run testmate-timeline --list
uv run testmate-timeline <run_id>
uv run testmate-timeline <run_id> --verbose
uv run testmate-timeline <run_id> --json
```

## How to Run Stage 2 (Test Writer)

```bash
# Run on a saved git diff file
uv run testmate-write-tests --diff-file .testmate/ai_job_bot_latest.diff --repo-ref koushiksr/ai_job_bot@17ce97b

# Or run directly on a local git revision range
uv run testmate-write-tests --git-range HEAD~1..HEAD --repo-ref HEAD
```

Generated `.py` files are written under `.testmate/generated/<run_id>/` (never executed by the agent), and the full input, output, model used, token counts, cost, duration, and errors are saved in the SQLite run log.

## Tests and Lint Checks

```bash
uv run pytest -v
uv run ruff check .
```
