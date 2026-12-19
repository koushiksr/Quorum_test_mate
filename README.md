# Testmate

Enterprise multi-agent test automation suite orchestrated by **one plain-code LangGraph `StateGraph`** with bounded review/fix loops, Jenkins execution, flaky rerun detection, QA feedback verdicts, golden evals, and a Git webhook trigger.

> Current status: **All 7 stages implemented** (`manager/`, `agents/`, `llm/`, `models/`, `runlog/`, `jenkins/`, `notes/`, `evals/`, `tests/`).

## Architecture (Single LangGraph `StateGraph`)

```mermaid
flowchart TD
    START([START]) --> write_tests["write_tests (strong LLM)"]
    write_tests --> review_tests["review_tests (strong LLM + deterministic checks)"]
    review_tests -->|"rejected & loop < 2"| write_tests
    review_tests -->|"approved"| run_jenkins["run_jenkins (commit + Jenkins + rerun once)"]
    review_tests -->|"max 2 loops / error"| record_skipped["record_skipped"]
    run_jenkins --> analyze_failures["analyze_failures (strong LLM)"]
    analyze_failures --> write_report["write_report (cheap LLM -> HTML + JSON)"]
    write_report --> END([END])
    record_skipped --> END
```

## Folder Layout

- `manager/` — Unified LangGraph `StateGraph` (`workflow.py`), live specialist bindings + Jenkins/rerun orchestration (`agent_steps.py`), deterministic Test Writer scorecard (`test_writer_eval.py`), step runner (`runner.py`), retry rules (`retry.py`), schema validation (`validation.py`), LangSmith tracing config (`tracing.py`), LangGraph Studio entrypoints (`studio.py`), read-only notes loader (`notes.py`), placeholder steps (`steps.py`), manual CLI (`cli.py`), single-step writer CLI (`write_tests_cli.py`), and Git webhook server (`webhook.py`).
- `agents/` — One file per specialist holding only its prompt and typed input/output Pydantic models: `test_writer.py`, `test_reviewer.py`, `failure_analyst.py`, `report_writer.py`.
- `llm/` — Single `LLMClient` interface (`base.py`), env-driven config/factory (`config.py`), and adapters for OpenAI/OpenAI-compatible internal/Ollama models (`openai_adapter.py`), Anthropic (`anthropic_adapter.py`), and Gemini (`gemini_adapter.py`).
- `jenkins/` — Jenkins REST API client + environment-vs-test failure classifier (`client.py`), branch commit helper (`git_commit.py`), and sample clean Windows `Jenkinsfile`.
- `models/` — Shared Pydantic v2 contracts (`contracts.py`) including sourced `HandoffNote`, plus run-log and QA verdict models (`runlog.py`).
- `runlog/` — Storage interface (`RunLogStore`) and SQLite implementation (`store.py`, swappable to Postgres later), timeline formatter (`timeline.py`), timeline CLI (`cli.py`), and QA verdict CLI (`feedback_cli.py`).
- `notes/` — Human-maintained Markdown memory notes (`test_conventions.md`, `app_layout.md`, `known_flaky_tests.md`, `past_mistakes.md`). Agents only read these files.
- `evals/` — Golden past changes (`cases/*.json`) and scoring script (`score.py`).
- `tests/` — Testmate's own automated test suite (isolated from `.env` LangSmith tracing via `conftest.py`).
- `langgraph.json` — Local Agent Server config exposing `testmate` and `testmate_live` in LangSmith Studio.
- `.env.example` — Sample environment config (`TESTMATE_*`, `LANGSMITH_*`, `LLM_*`, `JENKINS_*`).
- `requirements.txt` / `requirements-dev.txt` — Pinned dependencies exported from `uv.lock` for `pip` users.

## Setup

Requires Python 3.11+ (pinned to Python 3.12 in `.python-version`).

```bash
cp .env.example .env
uv sync --frozen
```

## How to Run Each Stage

### Stage 1 — Manager, Schema Checks & Timeline

```bash
uv run testmate-run --show-graph
uv run testmate-run --repo-ref main --watch
uv run testmate-run --repo-ref main --fail-step review_tests --fail-mode schema --watch
uv run testmate-timeline --list
uv run testmate-timeline <run_id> --json
```

### Stage 2 — Test Writer (via LangGraph) & Scorecard

```bash
uv run testmate-write-tests --diff-file .testmate/ai_job_bot_latest.diff --repo-ref koushiksr/ai_job_bot@17ce97b
```

### Stage 3 — Test Reviewer, Fix Loop (max 2) & Human Approval Pause

```bash
# Offline fix-loop limit proof
uv run testmate-run --repo-ref main --fail-step review_tests --fail-mode reject --watch

# Live run through all 4 specialists with optional interactive human approval before Jenkins
uv run testmate-run --mode live --diff-file .testmate/ai_job_bot_latest.diff --repo-ref koushiksr/ai_job_bot@17ce97b --require-approval --watch
```

### Stage 4 & 5 — Branch Commit, Jenkins, Flaky Rerun & HTML/JSON Reports

Set `JENKINS_URL`, `JENKINS_JOB_NAME`, `JENKINS_USER`, and `JENKINS_API_TOKEN` in `.env` (or omit `JENKINS_URL` to use the local dry-run Jenkins stub), and optionally pass `--commit-repo` / `--push-branch`:

```bash
uv run testmate-run --mode live --git-range HEAD~1..HEAD --commit-repo /path/to/product-repo --watch
```

Reports are written to `.testmate/reports/<run_id>.html` and `.testmate/reports/<run_id>.json`.

### Stage 6 — QA Verdicts & Evals Scoring

```bash
# Record QA team verdict on a failure (real_bug | flaky | wrong_diagnosis)
uv run testmate-feedback record <run_id> <test_id> --verdict flaky --notes "Passed on manual rerun" --by alice
uv run testmate-feedback list --run-id <run_id>

# Score agents against golden cases (mock baseline or live LLM)
uv run testmate-evals --mode mock
uv run testmate-evals --mode live --json
```

### Stage 7 — Manual Trigger & Git Push Webhook

```bash
# Manual trigger
uv run testmate-run --mode live --git-range HEAD~1..HEAD --repo-ref main --watch

# Git push webhook (set TESTMATE_WEBHOOK_SECRET in .env for HMAC-SHA256 verification)
uv run testmate-webhook --host 127.0.0.1 --port 8080 --mode placeholder
# Local dev only (unsigned):
uv run testmate-webhook --host 127.0.0.1 --port 8080 --allow-unsigned
```

### LangSmith Studio

```bash
uv run langgraph dev --allow-blocking --studio-url https://aws.smith.langchain.com
```

### Tests & Lint

```bash
uv run pytest -v
uv run ruff check .
```
