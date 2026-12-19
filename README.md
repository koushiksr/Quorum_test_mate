# Testmate

Enterprise multi-agent test automation suite orchestrated by **one plain-code LangGraph `StateGraph`** with a bounded review/fix loop.

> Current status: **Unified LangGraph orchestration active (Stages 1–3 complete in code, `run_jenkins` stub until Stage 4).** All four specialist agents (`test_writer`, `test_reviewer`, `failure_analyst`, `report_writer`) are wired directly into one LangGraph graph with the `write_tests ↔ review_tests` fix loop (max 2 fix loops) and optional human approval gate.

## Architecture (Single LangGraph `StateGraph`)

```mermaid
flowchart TD
    START([START]) --> write_tests["write_tests (strong LLM)"]
    write_tests --> review_tests["review_tests (strong LLM + deterministic checks)"]
    review_tests -->|"rejected & loop < 2"| write_tests
    review_tests -->|"approved"| run_jenkins["run_jenkins (placeholder until Stage 4)"]
    review_tests -->|"max 2 loops / error"| record_skipped["record_skipped"]
    run_jenkins --> analyze_failures["analyze_failures (strong LLM)"]
    analyze_failures --> write_report["write_report (cheap LLM)"]
    write_report --> END([END])
    record_skipped --> END
```

## Folder Layout

- `manager/` — Single LangGraph `StateGraph` (`workflow.py`), unified live bindings for all 4 specialists (`agent_steps.py`), deterministic Test Writer scorecard (`test_writer_eval.py`), step runner (`runner.py`), retry rules (`retry.py`), inter-step schema validation (`validation.py`), LangSmith tracing config (`tracing.py`), LangGraph Studio entrypoints (`studio.py`), read-only note loader (`notes.py`), placeholder steps (`steps.py`), and thin CLIs (`cli.py`, `write_tests_cli.py`).
- `agents/` — One file per specialist holding only its prompt and typed input/output models: `test_writer.py`, `test_reviewer.py`, `failure_analyst.py`, `report_writer.py`.
- `llm/` — Single `LLMClient` interface (`base.py`), env-driven config/factory (`config.py`), and adapters for OpenAI/OpenAI-compatible internal/Ollama models (`openai_adapter.py`), Anthropic (`anthropic_adapter.py`), and Gemini (`gemini_adapter.py`).
- `notes/` — Human-maintained Markdown memory notes (`test_conventions.md`, `app_layout.md`, `known_flaky_tests.md`, `past_mistakes.md`). Agents only read these files.
- `models/` — Shared Pydantic v2 contracts (`contracts.py`) including sourced `HandoffNote`, plus run-log models (`runlog.py`).
- `runlog/` — Storage interface (`RunLogStore`) and SQLite implementation (`store.py`, swappable to Postgres later), timeline formatter (`timeline.py`), and timeline CLI (`cli.py`).
- `tests/` — Testmate's own automated tests (isolated from `.env` LangSmith tracing via `conftest.py`).
- `langgraph.json` — Local Agent Server config exposing `testmate` (placeholder) and `testmate_live` (live agents) in LangSmith Studio.
- `.env.example` — Sample environment configuration (`TESTMATE_*`, `LANGSMITH_*`, `LLM_*`).
- `requirements.txt` / `requirements-dev.txt` — Pinned dependencies exported from `uv.lock` for `pip` users.

## Recreate the Exact Environment

Requires Python 3.11+ (pinned to Python 3.12 in `.python-version`).

```bash
cp .env.example .env
uv sync --frozen
```

## How to Run

### 1. Inspect the LangGraph diagram (shows the real fix loop)

```bash
uv run testmate-run --show-graph
```

### 2. Run the unified LangGraph pipeline

```bash
# Live multi-agent run through all 4 specialists + fix loop (uses .env LLM config)
uv run testmate-run --mode live --repo-ref koushiksr/ai_job_bot@17ce97b --diff-file .testmate/ai_job_bot_latest.diff --watch

# Live run with interactive human approval pause before Jenkins
uv run testmate-run --mode live --repo-ref koushiksr/ai_job_bot@17ce97b --diff-file .testmate/ai_job_bot_latest.diff --require-approval --watch

# Placeholder mode (offline) — passing run, schema failure, or fix-loop exhaustion
uv run testmate-run --repo-ref main --watch
uv run testmate-run --repo-ref main --fail-step review_tests --fail-mode schema --watch
uv run testmate-run --repo-ref main --fail-step review_tests --fail-mode reject --watch
```

### 3. Run only the `write_tests` node (still goes through LangGraph) + scorecard

```bash
uv run testmate-write-tests --diff-file .testmate/ai_job_bot_latest.diff --repo-ref koushiksr/ai_job_bot@17ce97b
```

### 4. Inspect runs & open in LangSmith Studio

```bash
uv run testmate-timeline --list
uv run testmate-timeline <run_id>
uv run testmate-timeline <run_id> --json

# Open visually in LangSmith Studio (both `testmate` and `testmate_live` graphs)
uv run langgraph dev --allow-blocking --studio-url https://aws.smith.langchain.com
```

### 5. Tests and lint

```bash
uv run pytest -v
uv run ruff check .
```
