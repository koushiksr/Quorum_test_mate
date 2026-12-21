# Testmate Enterprise — Architecture Specification (HLD, LLD & Sub-Flows)

> Live interactive showcase (static snapshot + in-browser GitHub framework detection):
> **https://koushiksr.github.io/Quorum_test_mate/**
>
> Source repository: **https://github.com/koushiksr/Quorum_test_mate**

---

## 1. Executive Summary & Hard Rules

**Testmate** is a multi-product, multi-agent test automation platform built around **one plain-code LangGraph `StateGraph` orchestrator** and **four bounded specialist agents**. When code changes in a product repository (or when QA clicks **Start QA Run** in the dashboard), Testmate auto-fetches the latest diff and app framework, drafts pytest tests, reviews them with up to two automated fix loops, optionally pauses for human approval, hands approved tests to Jenkins (or publishes them via PR to an independent framework test repository), classifies environment vs. product vs. flaky failures, and emits an autoescaped HTML + JSON QA report.

### 1.1 Real-Time QA Team Naming Map (Management ↔ Engineering)

Every user-facing view (dashboard, executive report, GitHub Pages showcase, CLI timeline, and docs) uses the same **real-time QA team names** while keeping internal Python/DB IDs stable:

| Team Role (Management View) | Code / Step ID | Layer / Responsibility |
|---|---|---|
| **QA Delivery Manager** | `manager/workflow.py` (`StateGraph`) | Plain-code orchestrator moving runs through fixed stages (max 2 rework rounds) |
| **Test Author** *(SDET)* | `write_tests` (`test_writer`) | Writes pytest modules and plan from diff + Team Playbook |
| **QA Reviewer** *(Senior QA)* | `review_tests` (`test_reviewer`) | Enforces 8 automated checks + approves or returns fix list |
| **QA Lead Sign-Off** | Human Approval Gate | Optional browser/CLI green light before tests enter the Test Lab |
| **Test Lab** *(Build Runner)* | `run_jenkins` (`jenkins/`) | Clean Windows/web Jenkins execution + rerun-once flaky detection |
| **Triage Engineer** *(Defect Triage)* | `analyze_failures` (`failure_analyst`) | Separates install/lab failures from product bugs and flags flaky tests |
| **Release Reporter** | `write_report` (`report_writer`) | Executive summary + autoescaped HTML/JSON report |
| **Team Playbook** | `notes/` + `products/<id>/notes/` | Human-governed Markdown conventions, layouts, known flaky tests |
| **Audit Log** | `runlog/` + SQLite | Run IDs, step timings, token costs, tags, PR URLs |
| **Quality Benchmarks** | `evals/` | Golden regression cases for measuring prompt/model upgrades |

### Non-Negotiable Architectural Rules

| # | Rule | Enforcement Mechanism |
|---|---|---|
| 1 | Plain-code orchestrator (**QA Delivery Manager**) | Fixed LangGraph `StateGraph` in `manager/workflow.py` with explicit conditional edges |
| 2 | Exactly four AI team roles, one job each | **Test Author** (`test_writer`), **QA Reviewer** (`test_reviewer`, max 2 fix loops), **Triage Engineer** (`failure_analyst`), **Release Reporter** (`report_writer`) |
| 3 | AI roles never execute tests or shell commands | Read-only `@tool` factories in `manager/agent_tools.py` (AST-only syntax check); only **Test Lab (Jenkins)** runs tests |
| 4 | Strict typed contracts at every boundary | Pydantic v2 models with `ConfigDict(extra="forbid")` validated in `manager/validation.py` |
| 5 | Every run tracked under a unique Run ID | `RunLogStore` protocol + `SqliteRunLogStore` (`runlog/store.py`) recording inputs, outputs, model, tokens, cost, duration, errors, tags, and PR links |
| 6 | Short sourced handoffs (no raw chat transcripts) | `HandoffNote` requiring `what_was_done` and `why` as `SourcedItem(text, source)` lists |
| 7 | Human-governed Markdown memory (no vector DB) | Shared `notes/*.md` + per-product `products/<id>/notes/*.md` merged read-only |
| 8 | Single provider-agnostic model interface | `LLMClient` protocol (`llm/base.py`) with `strong` / `cheap` tiers configured via env vars |
| 9 | Fixed approved test stack | `pytest` + `pywinauto` (Windows desktop) + `Selenium` (web) + `requests`/`httpx` (API) — **never Playwright** |

---

## 2. High-Level Design (HLD)

### 2.1 System Context

```mermaid
flowchart LR
    QA["QA Engineer / Lead"] -->|"1-Click Web UI or CLI"| UI["FastAPI Dashboard & API (ui/app.py)"]
    GH_DEV["Developer Git Push"] -->|"HMAC-SHA256 Webhook"| UI
    GH_DEV -->|"CLI / Webhook"| CLI["testmate-run / testmate-webhook"]

    UI --> ORCH["LangGraph StateGraph Orchestrator (manager/workflow.py)"]
    CLI --> ORCH

    ORCH -->|"Read-Only Fetch"| APP_REPO["Target Product Repos (Read-Only GitHub API / Local Git)"]
    ORCH -->|"Read-Only Notes & Prompts"| MEM["prompts/<agent>/v*.md + products/<id>/ + notes/"]
    ORCH -->|"Single LLMClient Interface"| LLM["LLM Backend (Ollama / OpenAI / Anthropic / Gemini)"]
    ORCH -->|"HTTP REST API"| JENKINS["Jenkins (Clean Windows / Web Agent)"]
    ORCH -->|"PR Branch Only"| TEST_REPOS["3 Independent Test Repos (web-selenium, windows-desktop, api)"]
    ORCH -->|"Persist Run & Tags"| DB["SQLite RunLog (.testmate/runlog.db)"]
    ORCH -->|"Optional Traces"| LS["LangSmith Tracing / Studio"]

    ORCH -->|"HTML + JSON"| REPORTS[".testmate/reports/<run_id>.html / .json"]
    REPORTS --> QA
    QA -->|"QA Verdict (real_bug / flaky / wrong_diagnosis)"| DB
```

### 2.2 Component Layers

```mermaid
flowchart TD
    subgraph L1["Trigger & Presentation Layer"]
        UI_APP["FastAPI UI & REST API (ui/app.py)"]
        CLI_ALL["CLIs (testmate-run, testmate-ui, testmate-write-tests, testmate-timeline, testmate-feedback, testmate-evals, testmate-webhook)"]
        PAGES["Static Showcase (docs/index.html + docs/data.json)"]
    end

    subgraph L2["Orchestration & Policy Layer (manager/)"]
        WF["workflow.py (StateGraph + Fix Loop + Skip Node)"]
        RUNNER["runner.py (StepRunner + Retry + Usage + Tracing)"]
        VAL["validation.py (Pydantic Contract Enforcement)"]
        STEPS["agent_steps.py (ReAct / Single-Shot + Guardrails + Jinja2)"]
        TOOLS["agent_tools.py (Read-Only LangChain Tools)"]
        FETCH["repo_fetcher.py (Auto-Fetch + Framework Detector)"]
        ROUTER["test_repo_router.py (Stack Router + PR Publisher)"]
        REG["prompts.py + products.py + notes.py"]
    end

    subgraph L3["Specialist Contracts & Model Layer"]
        AGENTS["agents/ (test_writer, test_reviewer, failure_analyst, report_writer)"]
        LLM_IF["llm/ (LLMClient + LLMClientChatModel + 3 Adapters)"]
        CONTRACTS["models/ (contracts.py + runlog.py)"]
    end

    subgraph L4["Execution, Persistence & Evaluation"]
        JENK["jenkins/ (client.py, git_commit.py, Jenkinsfile)"]
        STORE["runlog/ (store.py, timeline.py, feedback_cli.py)"]
        EVALS["evals/ (cases/*.json, score.py)"]
        TMPL["templates/ (index.html.j2, qa_report.html.j2)"]
    end

    L1 --> L2
    L2 --> L3
    L2 --> L4
    L3 --> L4
```

### 2.3 Independent Multi-Repository Strategy

Target product repositories stay **strictly read-only**. Instead of pushing generated tests into developer repositories (which risks CI breakage, PR noise, and write-permission sprawl), Testmate routes generated tests into **three decoupled, stack-based test repositories**:

| Destination Test Repository | Stack / Framework Scope | Default Products | Layout Inside Repo |
|---|---|---|---|
| `koushiksr/testmate-tests-web-selenium` | `pytest` + `Selenium` + `requests` (`web`, `hybrid`) | `ai_job_bot` (Next.js / Capacitor / TypeScript) | `tests/<product_id>/*.py` + `TESTMATE_META.json` |
| `koushiksr/testmate-tests-windows-desktop` | `pytest` + `pywinauto` (`desktop`) | `windows_desktop_sample` (.NET / Win32) | `tests/<product_id>/*.py` + `TESTMATE_META.json` |
| `koushiksr/testmate-tests-api` | `pytest` + `requests` + `httpx` (`api`) | `generic_enterprise` & backend APIs | `tests/<product_id>/*.py` + `TESTMATE_META.json` |

Every test repository ships its own `README.md`, `requirements.txt`, `pytest.ini`, `.gitignore`, and `Jenkinsfile`. Overriding the target repo for any specific product requires only setting `tests_repo_url` inside `products/<product_id>/profile.yaml` (or setting `TESTMATE_REPO_WEB_URL`, `TESTMATE_REPO_DESKTOP_URL`, `TESTMATE_REPO_API_URL` in `.env`).

### 2.4 Deployment Topologies

| Topology | What Runs | Purpose |
|---|---|---|
| **Local Live Demo** | `ollama serve` (`qwen2.5:3b`) + `uv run testmate-ui --port 8000` + SQLite | Full interactive UI, live ReAct/auto agents, approval gates, PR publishing |
| **Enterprise Production** | `testmate-ui` behind reverse proxy + cloud/internal vLLM endpoint + Postgres `RunLogStore` + Jenkins Windows agents | Multi-team CI automation triggered by Git HMAC webhooks |
| **GitHub Pages Showcase** | `docs/index.html` + `docs/data.json` + `docs/.nojekyll` | Always-on static demo (snapshot runs + live in-browser GitHub API framework detection). **Note:** GitHub Pages cannot host Python/FastAPI/Ollama. |

### 2.5 Security & Trust Boundaries

1. **Secret isolation:** `.env` is ignored by Git and never loaded into `docs/data.json`, API responses, or SQLite records (`LLMConfig` and `JenkinsConfig` only expose `has_api_key` / `has_api_token` booleans).
2. **Read-only agent sandbox:** `manager/agent_tools.py` enforces path containment (`root not in target.parents`), skips `.git`/`.venv`/`node_modules`, caps file reads at 4,000 chars, caps searches at 15 hits, and uses `ast.parse(...)` instead of `exec`/`pytest`/`subprocess`.
3. **Artifact & run-ID validation:** `ui/app.py` validates `run_id` against `^[A-Za-z0-9._-]+$` and resolves reports/traces strictly under `reports_dir` / `traces_dir`.
4. **Webhook authentication:** `POST /webhook/git` verifies `X-Hub-Signature-256` with constant-time `hmac.compare_digest` against `TESTMATE_WEBHOOK_SECRET` (returning `401` unless `--allow-unsigned` is explicitly passed for local development).
5. **HTML XSS prevention:** `templates/qa_report.html.j2` renders with Jinja2 `autoescape=select_autoescape(["html", "j2", "xml"])`, and `templates/index.html.j2` previews reports inside `<iframe sandbox="">` and writes dynamic text via `textContent`.
6. **Git branch safety:** `publish_tests_to_pr` and `commit_tests_to_branch` both refuse to push/commit directly to `main` or `master`, and reject filenames containing `<>:"|?*\/`.

### 2.6 Observability & Cost Accounting

- **SQLite RunLog (`.testmate/runlog.db`):** Authoritative structured ledger per `run_id` and `step_order` with `input_tokens`, `output_tokens`, `token_cost`, `duration_ms`, `model_used`, `tags`, `tests_repo`, `pushed_branch`, and `pr_url`.
- **ReAct Tool Trace (`.testmate/traces/<run_id>.json`):** Sidecar JSON recording every tool call (`agent`, `tool`, `input`, `preview`) and any `system:fallback` event without violating strict Pydantic step output schemas.
- **LangSmith Tracing & Studio:** `manager/tracing.py` validates `LANGSMITH_WORKSPACE_ID` UUIDs, attaches `run_id`/`repo_ref`/`trigger`/`mode` tags, and exposes `testmate` and `testmate_live` graphs via `langgraph.json` (`manager/studio.py`).

---

## 3. Low-Level Design (LLD)

### 3.1 Repository Directory Map

| Path | Responsibility |
|---|---|
| `manager/workflow.py` | Compiles LangGraph `StateGraph` (`build_workflow_graph`), `run_workflow`, `StepSpec`, conditional routers, and `record_skipped` node |
| `manager/agent_steps.py` | `AgentRuntime`, `call_json_agent`, `_run_react_or_single_shot`, all 5 `live_*` step handlers, deterministic reviewer/analyst guardrails, Jinja2 report rendering |
| `manager/agent_tools.py` | Read-only `@tool` factories (`build_writer_tools`, `build_reviewer_tools`, `build_analyst_tools`) with path containment and trace logging |
| `manager/repo_fetcher.py` | `fetch_repo_context`, `parse_github_slug`, `detect_frameworks_from_files`, `enrich_product_from_context` |
| `manager/test_repo_router.py` | `resolve_tests_repo`, `build_run_tags`, `publish_tests_to_pr`, filename/slug sanitizers |
| `manager/prompts.py` | YAML-frontmatter Markdown prompt loader (`load_prompt`, `list_prompt_versions`, `list_all_prompts`) |
| `manager/products.py` | `ProductProfile`, `list_products`, `load_product`, `build_custom_product`, `merge_product_notes` |
| `manager/notes.py` | Shared Markdown memory loader (`load_notes`) |
| `manager/runner.py` | `StepRunner`: input validation, bounded retry, output validation, usage capture, SQLite persistence, LangSmith `@traceable` |
| `manager/validation.py` | `validate_contract`, `StepExecutionError`, `StepSchemaError`, payload summarization |
| `manager/retry.py` | `RetryPolicy` (`max_attempts=1`, `max_review_loops=2`) and `run_with_retry` |
| `manager/test_writer_eval.py` | Deterministic 8-check quality scorecard for generated pytest modules |
| `manager/tracing.py` | LangSmith env config, UUID validation, secret-safe status formatting |
| `manager/studio.py` | `graph` (`placeholder`) and `live_graph` (`live`) entrypoints for LangGraph Studio |
| `manager/steps.py` | Deterministic Stage 1 placeholder handlers and `FaultInjection` helpers |
| `manager/cli.py` | `testmate-run` CLI entrypoint |
| `manager/write_tests_cli.py` | `testmate-write-tests` single-node CLI (stops after `write_tests` and prints scorecard) |
| `manager/webhook.py` | `verify_github_signature`, `parse_push_event`, and standalone `testmate-webhook` HTTP server |
| `agents/*.py` | Specialist Pydantic input/output models and fallback prompts (`test_writer.py`, `test_reviewer.py`, `failure_analyst.py`, `report_writer.py`) |
| `llm/base.py` | `LLMClient` protocol, `LLMRequest`, `LLMResponse`, `ToolCallRequest`, `LLMToolTurn`, `compute_token_cost` |
| `llm/config.py` | Env-driven `get_llm_config` and `create_llm_client` (supports tier + optional model override) |
| `llm/openai_adapter.py` | OpenAI / Ollama / vLLM adapter (`json_schema` strict mode + OpenAI `tools`) |
| `llm/anthropic_adapter.py` | Anthropic `/v1/messages` adapter (`tool_use` / `tool_result` conversion) |
| `llm/gemini_adapter.py` | Gemini `generateContent` adapter (`functionCall` / `functionResponse` conversion) |
| `llm/react_model.py` | `LLMClientChatModel(BaseChatModel)` bridging `LLMClient` into `create_react_agent` with cumulative token tracking |
| `jenkins/client.py` | `JenkinsClient` REST API trigger/poll/fetch + `classify_jenkins_result` (env vs. test failure) |
| `jenkins/git_commit.py` | Local branch commit helper blocking `main`/`master` |
| `jenkins/Jenkinsfile` | Sample clean Windows agent pipeline (install, launch check, pytest, JUnit XML) |
| `models/contracts.py` | `SourcedItem`, `HandoffNote`, `RunRequest`, `FaultInjection`, placeholder step contracts, `PipelineResult` |
| `models/runlog.py` | `RunStatus`, `StepStatus`, `VerdictType`, `FeedbackRecord`, `StepRecord`, `RunRecord`, `RunDetail` |
| `runlog/store.py` | `RunLogStore` protocol, `SqliteRunLogStore` (with auto-migration), `generate_run_id` |
| `runlog/timeline.py` | Text timeline and run-list formatters |
| `runlog/cli.py` | `testmate-timeline` CLI |
| `runlog/feedback_cli.py` | `testmate-feedback` QA verdict CLI |
| `evals/cases/*.json` | Golden regression cases (`dispatch_email_suppression`, `env_install_failure`, `flaky_selenium_wait`) |
| `evals/score.py` | `testmate-evals` scorer (`mock` / `live`, `--agent-strategy`, `--prompt-version`, `--product`) |
| `ui/app.py` | FastAPI dashboard server, REST API, in-memory approval gates, background threads, unified `/webhook/git` |
| `templates/*.j2` | `index.html.j2` (1-click multi-product dashboard) and `qa_report.html.j2` (autoescaped QA report) |
| `prompts/<agent>/v1.md` | External versioned Markdown prompts with YAML frontmatter |
| `products/<id>/profile.yaml` | Multi-product configuration + optional `notes/*.md` |
| `docs/` | Static GitHub Pages showcase (`index.html`, `data.json`, `.nojekyll`) |
| `_build_backend.py` | Build hook mapping `build_editable` → `build_wheel` to prevent macOS `UF_HIDDEN` `.pth` skipping |

### 3.2 LangGraph `WorkflowState` & Step Contracts

`WorkflowState` (`TypedDict` in `manager/workflow.py`):
- `run_id: str`
- `request: dict[str, Any]` (`RunRequest` serialized)
- `fault: dict[str, Any] | None` (`FaultInjection` for deterministic Stage 1 testing)
- `mode: str` (`"placeholder"` or `"live"`)
- `step_outputs: dict[str, dict[str, Any]]` (latest validated output per step)
- `fix_list: list[str]` (stringified reviewer issues passed back into `write_tests`)
- `review_loops: int` (0 initially; incremented up to `max_review_loops=2`)
- `next_step_order: int` (monotonically incrementing row key in `steps`)
- `completed_steps: int` (highest pipeline step order completed for skip tracking)
- `failed_step: str | None`, `error: str | None`, `stop_after: str | None`

| Order | Node Name | Live Input Model | Live Output Model | Tier | Prompt File | Read-Only Tools |
|---|---|---|---|---|---|---|
| 1 | `write_tests` | `TestWriterAgentInput` | `TestWriterAgentOutput` | `strong` | `prompts/test_writer/v1.md` | `read_product_notes`, `read_repo_file`, `search_repo`, `validate_pytest_syntax`, `check_test_policy` |
| 2 | `review_tests` | `TestReviewerAgentInput` | `TestReviewerAgentOutput` | `strong` | `prompts/test_reviewer/v1.md` | `read_product_notes`, `read_repo_file`, `run_writer_scorecard` |
| 3 | `run_jenkins` | `JenkinsRunInput` | `JenkinsRunOutput` | none (API) | — | — (calls JenkinsClient or dry-run stub) |
| 4 | `analyze_failures` | `FailureAnalystAgentInput` | `FailureAnalystAgentOutput` | `strong` | `prompts/failure_analyst/v1.md` | `read_product_notes`, `query_past_runs`, `search_jenkins_log` |
| 5 | `write_report` | `ReportWriterAgentInput` | `ReportWriterAgentOutput` | `cheap` | `prompts/report_writer/v1.md` | — (single-shot `_ReportSummaryPayload` + Jinja2 template) |

### 3.3 External Prompt Format & Versioning

Every prompt lives under `prompts/<agent>/<version>.md` with YAML frontmatter and mandatory `## SYSTEM` and `## USER` sections:

```markdown
---
agent: test_writer
version: v1
tier: strong
---
## SYSTEM
...instructions...

## USER
Run ID: {run_id}
Product: {product_summary}
...
```

`manager/prompts.py` sorts versions numerically (`v2` before `v10`) so `version="latest"` always selects the highest version. Comparing prompt revisions requires zero code edits: add `v2.md` and run `testmate-evals --mode live --prompt-version v2`.

### 3.4 SQLite RunLog Schema & Auto-Migration

```mermaid
erDiagram
    RUNS ||--o{ STEPS : "contains"
    RUNS ||--o{ FEEDBACK : "receives"

    RUNS {
        TEXT run_id PK
        TEXT status
        TEXT trigger
        TEXT repo_ref
        TEXT product_id
        TEXT tags_json
        TEXT tests_repo
        TEXT pushed_branch
        TEXT pr_url
        TEXT started_at
        TEXT finished_at
        REAL duration_ms
        TEXT error
    }

    STEPS {
        TEXT run_id PK
        INTEGER step_order PK
        TEXT step_name
        TEXT status
        TEXT input_json
        TEXT output_json
        TEXT model_used
        INTEGER input_tokens
        INTEGER output_tokens
        REAL token_cost
        REAL duration_ms
        TEXT error
        TEXT started_at
        TEXT finished_at
    }

    FEEDBACK {
        INTEGER id PK
        TEXT run_id FK
        TEXT test_id
        TEXT verdict
        TEXT notes
        TEXT recorded_by
        TEXT recorded_at
    }
```

On startup, `SqliteRunLogStore.initialize()` inspects `PRAGMA table_info(runs)` and safely applies `ALTER TABLE runs ADD COLUMN ...` for any missing Enterprise v2 column (`product_id`, `tags_json`, `tests_repo`, `pushed_branch`, `pr_url`), preserving older run histories without data loss. Passing `db_path=":memory:"` holds one open connection with `check_same_thread=False` for isolated multi-threaded tests.

### 3.5 Deterministic Quality Guardrails

Even if an LLM hallucinates or is too small, plain code enforces hard invariants:

1. **Stack & Path Policy (`_check_stack_policy`):** Rejects Playwright imports, absolute paths, `..` traversal, and non-`.py` paths before writing files.
2. **Test Writer 8-Check Scorecard (`manager/test_writer_eval.py`):** Checks `valid_python_syntax`, `has_test_functions`, `has_real_assertions`, `no_playwright`, `no_test_runner_calls`, `stack_matches_target`, `diff_grounded`, `handoff_sourced`.
3. **Reviewer Hard Gate (`_enforce_deterministic_review`):** Forces `approved=False` and prepends blocker `ReviewIssue` items whenever any of the 8 checks fail—even if the LLM returned `approved=True`.
4. **Analyst Hard Gate (`_enforce_deterministic_analysis`):** Guarantees an `environment` `FailureGroup` when `not environment_ok`, and guarantees a `flaky` `FailureGroup` + `flaky_tests` entry whenever any test passed on rerun.
5. **Report Rendering (`_render_qa_report_html`):** Cheap-tier LLM produces only `{report_summary, recommended_actions, handoff}` (`_ReportSummaryPayload`); Jinja2 renders HTML deterministically with autoescaping enabled.

### 3.6 FastAPI REST API Surface (`ui/app.py`)

| Method & Path | Purpose | Status Codes |
|---|---|---|
| `GET /` | Renders 1-click multi-product dashboard (`index.html.j2`) | `200` |
| `GET /api/health` | Basic health, product count, prompt agent count, defaults | `200` |
| `GET /api/system-status` | Live LLM health (Ollama `/api/tags` ping or key check) + Jenkins mode | `200` |
| `GET /api/products` | Sorted product profiles (repos with `repo_url` first) | `200` |
| `GET /api/prompts` | `{agent: [versions...]}` for dropdowns | `200` |
| `POST /api/inspect` | Auto-fetches commit, diff, frameworks, tags, and destination test repo | `200`, `404` |
| `GET /api/tags` | Sorted unique `product:*` and `stack:*` tags across runs | `200` |
| `GET /api/runs?limit=25&tag=...` | Recent runs merged with live approval/meta state, filterable by tag | `200` |
| `POST /api/runs` | Auto-fetches context if diff omitted and starts LangGraph in background | `202`, `400`, `404` |
| `GET /api/runs/{run_id}` | Full `RunDetail`, step timeline, tool trace, report flags, feedback | `200`, `400`, `404` |
| `POST /api/runs/{run_id}/approve` | Signals paused `threading.Event` gate (`{approved: bool}`) | `200`, `400`, `409` |
| `POST /api/runs/{run_id}/publish-pr` | Publishes generated `.py` files onto PR branch in framework test repo | `200`, `400`, `404` |
| `GET /api/runs/{run_id}/report.html` | Serves autoescaped HTML report safely | `200`, `400`, `404` |
| `GET /api/runs/{run_id}/report.json` | Serves JSON drill-down report safely | `200`, `400`, `404` |
| `POST /api/runs/{run_id}/feedback` | Persists QA verdict (`real_bug`, `flaky`, `wrong_diagnosis`) | `201`, `400`, `404` |
| `POST /api/evals/mock` | Runs `evals/score.py` in `mock` mode | `200` |
| `POST /webhook/git` | HMAC-SHA256 verified Git push trigger | `202`, `400`, `401` |

### 3.7 Environment Variables

| Group | Variables | Purpose |
|---|---|---|
| Core | `TESTMATE_DB_PATH`, `TESTMATE_LOG_LEVEL` | SQLite path & log level |
| Enterprise v2 | `TESTMATE_PROMPT_VERSION`, `TESTMATE_AGENT_STRATEGY` | Default prompt version (`latest`) & strategy (`auto` / `react` / `single_shot`) |
| LLM | `LLM_PROVIDER`, `LLM_STRONG_MODEL`, `LLM_CHEAP_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_TIMEOUT_SECONDS`, `LLM_INPUT_COST_PER_1M`, `LLM_OUTPUT_COST_PER_1M` | Provider-agnostic model & cost config (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`/`GOOGLE_API_KEY` fallbacks) |
| Jenkins | `JENKINS_URL`, `JENKINS_JOB_NAME`, `JENKINS_USER`, `JENKINS_API_TOKEN`, `JENKINS_POLL_INTERVAL_SECONDS`, `JENKINS_TIMEOUT_SECONDS` | Optional REST API integration (omitting `JENKINS_URL` uses dry-run stub) |
| Git / Webhook | `GITHUB_TOKEN`, `TESTMATE_WEBHOOK_SECRET`, `TESTMATE_REPO_WEB_URL`, `TESTMATE_REPO_DESKTOP_URL`, `TESTMATE_REPO_API_URL` | Private GitHub auto-fetch, webhook HMAC secret, destination test repo overrides |
| Tracing | `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT`, `LANGSMITH_WORKSPACE_ID` | Regional LangSmith tracing (AWS US uses `https://aws.api.smith.langchain.com`) |

### 3.8 Packaging Note (macOS `UF_HIDDEN`)

On macOS environments where dot-prefixed folders (`.venv`) inherit the `UF_HIDDEN` file flag, Python 3.12's `site.py` skips `.pth` files inside `.venv`, breaking editable installs. `_build_backend.py` redirects `build_editable` to `build_wheel` and `[tool.uv] cache-keys` triggers clean rebuilds whenever any top-level package changes (`agents`, `evals`, `jenkins`, `llm`, `manager`, `models`, `runlog`, `ui`).

---

## 4. Detailed Sub-Flows

### 4.1 End-to-End Orchestration & Bounded Review/Fix Loop

```mermaid
flowchart TD
    START([START]) --> WT["1. write_tests (Test Writer, strong tier)"]
    WT -->|"step failed / bad schema / Playwright"| SKIP["record_skipped (mark downstream SKIPPED)"]
    WT -->|"stop_after == write_tests"| END([END])
    WT -->|"ok"| RT["2. review_tests (Test Reviewer + 8-check gate)"]

    RT -->|"rejected & review_loops < 2 (append fix_list, review_loops++)"| WT
    RT -->|"rejected & review_loops >= 2 OR human rejected OR schema error"| SKIP
    RT -->|"approved & stop_after == review_tests"| END
    RT -->|"approved (+ optional human approval)"| JK["3. run_jenkins (commit + trigger + rerun once)"]

    JK -->|"step failed"| SKIP
    JK -->|"ok (env_ok or env failure)"| FA["4. analyze_failures (Failure Analyst + hard gates)"]

    FA -->|"step failed"| SKIP
    FA -->|"ok"| WR["5. write_report (cheap summary + Jinja2 HTML/JSON)"]

    WR -->|"step failed"| SKIP
    WR -->|"ok"| END
    SKIP --> END
```

Every transition logs a `StepRecord` with an incrementing `step_order`, so a run that triggers 1 fix loop records:
`1. write_tests` → `2. review_tests (rejected)` → `3. write_tests (with fix_list)` → `4. review_tests (approved)` → `5. run_jenkins` → `6. analyze_failures` → `7. write_report`.

### 4.2 Auto-Fetch & Framework Detection Sub-Flow

```mermaid
sequenceDiagram
    actor User
    participant UI as Dashboard (index.html.j2)
    participant API as FastAPI (/api/inspect & /api/runs)
    participant Fetch as repo_fetcher.py
    participant GH as GitHub API / Local Git
    participant Router as test_repo_router.py

    User->>UI: Select product OR paste repo URL / path
    UI->>API: POST /api/inspect
    API->>Fetch: fetch_repo_context(product, repo_url, repo_dir)
    alt Local directory provided
        Fetch->>GH: git log -1 + git diff HEAD~1..HEAD + read manifests
    else GitHub URL provided
        Fetch->>GH: GET /commits?per_page=1 + commit diff + /contents + package.json
    else Profile only
        Fetch-->>API: Product profile defaults + warning note
    end
    Fetch->>Fetch: detect_frameworks_from_files(...) (flags Playwright -> Selenium)
    Fetch-->>API: RepoContext (frameworks, product_type, stack, diff, commit)
    API->>Router: resolve_tests_repo() + build_run_tags()
    API-->>UI: Context + tags + destination test repo
    User->>UI: Click Start QA Run (1 click)
```

### 4.3 Bounded Read-Only ReAct Specialist & Auto-Fallback Sub-Flow

```mermaid
stateDiagram-v2
    [*] --> CheckStrategy
    CheckStrategy --> SingleShot: agent_strategy == "single_shot" OR no tools
    CheckStrategy --> ReActLoop: agent_strategy in ("auto", "react")

    state ReActLoop {
        [*] --> ModelTurn
        ModelTurn --> ToolExec: tool_calls emitted
        ToolExec --> ModelTurn: append ToolMessage (log to tool_trace)
        ModelTurn --> ParseValidate: final AIMessage (recursion_limit=8)
    }

    ParseValidate --> Done: valid JSON & Pydantic schema passes
    ParseValidate --> StrictFail: error AND strategy == "react"
    ParseValidate --> Fallback: error (unsupported tools / recursion / invalid JSON) AND strategy == "auto"

    Fallback --> SingleShot: append tool observations + strict json_schema
    SingleShot --> Done: valid JSON & Pydantic schema passes (sum token usage)
    StrictFail --> [*]
    Done --> [*]
```

- When running against **tool-capable models** (`qwen2.5:3b`, OpenAI, Anthropic, Gemini), specialists call read-only tools (`validate_pytest_syntax`, `check_test_policy`, `query_past_runs`, `search_jenkins_log`, `read_repo_file`, `read_product_notes`).
- When running against **non-tool models** (like `tinyllama`) or when a small local model drops a required JSON field, `"auto"` mode logs `system:fallback` to `.testmate/traces/<run_id>.json`, carries all gathered tool observations forward, runs one strict `json_schema` pass, and sums token usage across both phases.

### 4.4 Independent Multi-Repo Routing, Tagging & PR Publishing Sub-Flow

```mermaid
sequenceDiagram
    participant WF as workflow.py / ui/app.py
    participant Router as test_repo_router.py
    participant Cache as .testmate/test_repos/<repo>
    participant Remote as GitHub (koushiksr/testmate-tests-*)
    participant DB as SqliteRunLogStore

    WF->>Router: resolve_tests_repo(product, detected_stack)
    Router-->>WF: URL + short name (web-selenium | windows-desktop | api)
    WF->>Router: build_run_tags(product, detected_stack)
    Router-->>WF: ["product:<id>", "stack:pytest", "stack:<tool>"]
    WF->>DB: create_run(..., product_id, tags, tests_repo)

    Note over WF,Remote: Triggered via "Push Tests as PR" button or auto_publish_pr=true
    WF->>Router: publish_tests_to_pr(product_id, run_id, source_files, tests_repo_url)
    Router->>Router: Validate .py files & reject unsafe filenames / main branch
    Router->>Cache: git clone --depth 1 (or fetch origin main)
    Router->>Cache: git checkout -B testmate/<product_id>/<run_id>
    Router->>Cache: Copy *.py + write tests/<product_id>/TESTMATE_META.json
    Router->>Cache: git add + git commit + git push -u origin <branch>
    Router->>Remote: gh pr create --base main --head <branch>
    Remote-->>Router: Pull Request URL
    Router-->>WF: PublishResult(status="pr_opened", pr_url, branch_name)
    WF->>DB: update_run_publish(run_id, tests_repo, pushed_branch, pr_url)
```

### 4.5 Human Approval Gate Sub-Flow

```mermaid
sequenceDiagram
    participant Node as review_tests node
    participant UI as ui/app.py (_ApprovalGate)
    actor Lead as QA Lead (Browser / CLI)
    participant Next as run_jenkins node

    Node->>Node: Reviewer approved & deterministic checks passed
    alt CLI (--require-approval)
        Node->>Lead: Prompt stdin "[y/N]"
        Lead-->>Node: y / N
    else Web UI (require_approval=true)
        Node->>UI: Create threading.Event, set awaiting_approval=true
        UI-->>Lead: Show yellow Approval Banner (Approve / Reject)
        Note over Node,UI: Worker thread waits (timeout=3600s)
        Lead->>UI: POST /api/runs/{run_id}/approve {approved}
        UI->>Node: gate.approved = value; gate.event.set()
    end
    alt Approved == true
        Node->>Next: Proceed to run_jenkins
    else Approved == false or timeout
        Node-->>UI: Mark review_tests FAILED -> route to record_skipped
    end
```

### 4.6 Jenkins Execution, Env Classification & Rerun-Once Flaky Detection

```mermaid
flowchart TD
    START([run_jenkins]) --> CFG{"JENKINS_URL configured?"}
    CFG -->|"No"| STUB["placeholder_run_jenkins (dry-run stub #101)"]
    CFG -->|"Yes"| COMMIT{"commit_repo_dir set?"}
    COMMIT -->|"Yes"| BR["commit_tests_to_branch (testmate/<prefix>/<run_id>)"]
    COMMIT -->|"No"| TRIG["POST /buildWithParameters (TEST_BRANCH)"]
    BR --> TRIG

    TRIG --> POLL["Poll queue -> build -> consoleText + testReport"]
    POLL --> CLS["classify_jenkins_result()"]
    CLS --> ENV{"environment_ok?"}
    ENV -->|"False (install/launch/agent)"| RET_ENV["Return environment_ok=False, stage, error (no rerun)"]
    ENV -->|"True & failures > 0"| RERUN["Rerun ONLY_TESTS once"]
    RERUN --> CMP{"Passed on rerun?"}
    CMP -->|"Yes"| FLAKY["Mark rerun_status='passed', add to flaky_from_rerun"]
    CMP -->|"No"| REAL["Mark rerun_status='failed' (persistent failure)"]
    FLAKY --> OUT([Return JenkinsRunOutput])
    REAL --> OUT
    ENV -->|"True & 0 failures"| OUT
    RET_ENV --> OUT
    STUB --> OUT
```

### 4.7 Deterministic Analysis Guardrails & Report Generation

```mermaid
flowchart LR
    JK["JenkinsRunOutput"] --> FA["Failure Analyst (strong tier, ReAct)"]
    FA --> GUARD["_enforce_deterministic_analysis()"]
    GUARD -->|"Guarantee env group if !environment_ok"| NORM["Validated FailureAnalystAgentOutput"]
    GUARD -->|"Guarantee flaky group if rerun passed"| NORM
    NORM --> RW["Report Writer (cheap tier, _ReportSummaryPayload)"]
    RW --> JINJA["Jinja2 qa_report.html.j2 (autoescape=True)"]
    JINJA --> HTML[".testmate/reports/<run_id>.html"]
    NORM --> JSON[".testmate/reports/<run_id>.json (drill-down)"]
```

### 4.8 QA Feedback Loop, Golden Evals & Prompt-Version Comparison

```mermaid
flowchart LR
    REPORT["QA Team reviews HTML/JSON report"] --> FB["testmate-feedback record / POST /api/runs/{id}/feedback"]
    FB --> FDB["SQLite feedback table (real_bug | flaky | wrong_diagnosis)"]
    FDB -.->|"Human curates new note or golden case"| CASES["evals/cases/*.json + notes/*.md"]
    CASES --> EVAL["testmate-evals --mode mock|live --agent-strategy ... --prompt-version vN"]
    PROMPT_CHG["New prompts/<agent>/v2.md"] --> EVAL
    EVAL --> SCORE["CaseScore & EvalReport (avg score, pass/fail, missing terms)"]
```

---

## 5. Design Trade-offs & Known Boundaries

| Area | Decision | Trade-off & Mitigation |
|---|---|---|
| Orchestration | Plain-code `StateGraph` + bounded ReAct *inside* nodes | Predictable enterprise control and auditability instead of unbounded agent-to-agent chatter |
| Test Repos | 3 independent stack-based repos instead of pushing into product repos | Zero risk to app CI/permissions and low repo sprawl; requires linking `tests_repo_url` or Jenkins jobs |
| Local LLM Demo | `qwen2.5:3b` (1.9 GB, tool-capable) on 8 GB RAM | Runs offline with zero API cost, but slower (~7 tok/s in multi-turn ReAct); `single_shot` or cloud endpoints give much faster/stronger results |
| Memory | Markdown notes + SQLite RunLog (no vector DB) | Human-auditable and git-versioned; scales cleanly to small/medium note sets |
| Hosting | GitHub Pages (`docs/`) + local/hosted `testmate-ui` | Pages provides a zero-cost shareable showcase with live GitHub detection, while Python/LangGraph/Ollama requires a Python runtime (local, Render, Railway, or Fly.io) |
| LangGraph Import | `langgraph.prebuilt.create_react_agent` | Emits a `LangGraphDeprecatedSinceV10` warning in LangGraph 1.3.x pointing to `langchain.agents.create_agent`; kept intentionally to avoid adding full `langchain` dependency until migration |
