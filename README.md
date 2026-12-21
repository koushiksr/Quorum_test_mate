# Testmate

Enterprise multi-agent test automation suite orchestrated by **one plain-code LangGraph `StateGraph`** with bounded review/fix loops, Jenkins execution, flaky rerun detection, QA feedback verdicts, golden evals, and a Git webhook trigger.

> Current status: **All 7 stages + Enterprise v2 implemented** (external versioned prompts, multi-product profiles, auto repo/framework detection, independent per-stack test repos with PR publishing, bounded read-only ReAct agents, deterministic Jinja2 QA reports, FastAPI multi-product dashboard, and [GitHub Pages showcase](https://koushiksr.github.io/Quorum_test_mate/)).
>
> **Management & Tech Lead master brief:** **[EXECUTIVE_BRIEF.md](EXECUTIVE_BRIEF.md)**
> Full HLD, LLD, data model, and Mermaid sub-flows: **[ARCHITECTURE.md](ARCHITECTURE.md)**.
> Focused agent-only orchestration flow ("the brain"): **[AGENT_ORCHESTRATION.md](AGENT_ORCHESTRATION.md)**.

## Meet the Testmate QA Team

Testmate runs like a real-time software QA team coordinated by a **plain-code QA Delivery Manager** (LangGraph `StateGraph`):

| Team Role | Step ID | Responsibility | Engine |
|---|---|---|---|
| **QA Delivery Manager** | `manager/` | Coordinates stages in fixed order, enforces contracts, caps rework at 2 rounds | Plain code (not AI) |
| **Test Author** *(SDET)* | `write_tests` | Reads diff + Team Playbook and writes pytest files + plan | `strong` LLM (ReAct) |
| **QA Reviewer** *(Senior QA)* | `review_tests` | Reviews tests + 8 automated checks; returns approved or fix list (max 2 rounds) | `strong` LLM (ReAct) |
| **QA Lead Sign-Off** | approval gate | Optional human green light before tests enter the Test Lab | Human |
| **Test Lab** *(Build Runner)* | `run_jenkins` | Installs build, runs tests on clean Windows/web agent, reruns failures once | Jenkins (not AI) |
| **Triage Engineer** *(Defect Triage)* | `analyze_failures` | Groups root causes, separates lab failures from real bugs, flags flaky tests | `strong` LLM (ReAct) |
| **Release Reporter** | `write_report` | Produces 30-second executive HTML report + JSON drill-down | `cheap` LLM + Jinja2 |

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

- `manager/` — Unified LangGraph `StateGraph` (`workflow.py`), live specialist bindings + bounded ReAct loop + Jinja2 report rendering (`agent_steps.py`), strictly read-only LangChain tools (`agent_tools.py`), external prompt loader (`prompts.py`), multi-product profile loader (`products.py`), deterministic Test Writer scorecard (`test_writer_eval.py`), step runner (`runner.py`), retry rules (`retry.py`), schema validation (`validation.py`), LangSmith tracing config (`tracing.py`), LangGraph Studio entrypoints (`studio.py`), read-only notes loader (`notes.py`), placeholder steps (`steps.py`), manual CLI (`cli.py`), single-step writer CLI (`write_tests_cli.py`), and Git webhook server (`webhook.py`).
- `prompts/` — External versioned Markdown prompts (`prompts/<agent>/v1.md`) loaded by `manager/prompts.py`.
- `products/` — Dynamic multi-product profiles (`products/<product_id>/profile.yaml` + optional per-product `notes/*.md`) so one Testmate instance serves many desktop, web, API, or hybrid products.
- `templates/` — Jinja2 HTML templates: autoescaped enterprise QA report (`qa_report.html.j2`) and multi-product web dashboard (`index.html.j2`).
- `ui/` — FastAPI multi-product dashboard, REST API, live approval gates, report viewer, QA verdict form, mock eval runner, and `/webhook/git` endpoint (`app.py`).
- `agents/` — One file per specialist holding only its prompt and typed input/output Pydantic models: `test_writer.py`, `test_reviewer.py`, `failure_analyst.py`, `report_writer.py`.
- `llm/` — Single `LLMClient` interface (`base.py`), LangChain `BaseChatModel` bridge for `create_react_agent` (`react_model.py`), env-driven config/factory (`config.py`), and tool-calling adapters for OpenAI/OpenAI-compatible internal/Ollama models (`openai_adapter.py`), Anthropic (`anthropic_adapter.py`), and Gemini (`gemini_adapter.py`).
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

### Enterprise Multi-Product Web UI & API

```bash
uv run testmate-ui --host 127.0.0.1 --port 8000 --allow-unsigned
```

Open `http://127.0.0.1:8000` to pick a product profile (or enter a custom product), choose prompt version and agent strategy (`auto`, `react`, or `single_shot`), upload/paste a git diff, approve or reject paused runs, inspect ReAct tool traces, view autoescaped HTML/JSON QA reports, record QA verdicts, and run mock evals.

### CLI Flags (Enterprise v2)

```bash
# Run against a product profile with read-only local repo tools and versioned prompts
uv run testmate-run --mode live --product ai_job_bot --agent-strategy auto --prompt-version v1 \
  --diff-file .testmate/ai_job_bot_latest.diff --watch

# Compare eval scores across prompt versions and agent strategies
uv run testmate-evals --mode live --agent-strategy react --prompt-version v1
uv run testmate-evals --mode live --agent-strategy single_shot --prompt-version v1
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
