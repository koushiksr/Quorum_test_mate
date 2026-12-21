# Testmate Enterprise — Real-Time AI QA Team

[![GitHub Pages Showcase](https://img.shields.io/badge/Live%20Showcase-GitHub%20Pages-1d4ed8)](https://koushiksr.github.io/Quorum_test_mate/)
[![CI Harness](https://github.com/koushiksr/Quorum_test_mate/actions/workflows/ci.yml/badge.svg)](https://github.com/koushiksr/Quorum_test_mate/actions/workflows/ci.yml)

**Everything in one place — rendered directly on GitHub.** Testmate turns multi-agent test automation into a **governed, real-time QA Team** coordinated by a **plain-code LangGraph `StateGraph`**, backed by a **10-check deterministic harness**, **bounded read-only ReAct tools**, **read-only MCP (`testmate-mcp`)**, **independent per-stack test repos**, and a **1-click multi-product dashboard**.

> **Quick Links:**
> - **Interactive Showcase (GitHub Pages):** https://koushiksr.github.io/Quorum_test_mate/
> - **Independent Test Repos:** [web-selenium](https://github.com/koushiksr/testmate-tests-web-selenium) · [windows-desktop](https://github.com/koushiksr/testmate-tests-windows-desktop) · [api](https://github.com/koushiksr/testmate-tests-api)
> - **Companion Deep Docs:** [EXECUTIVE_BRIEF.md](EXECUTIVE_BRIEF.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [AGENT_ORCHESTRATION.md](AGENT_ORCHESTRATION.md) · [skills/testmate-qa/SKILL.md](skills/testmate-qa/SKILL.md)

---

## 1. Executive Summary (30-Second Pitch)

Every code change creates manual regression work across desktop, web, and API products — and naive "AI agent" demos fail in enterprise settings because they hallucinate, loop forever, leak secrets, or touch developer repos directly.

**Testmate** models automation as a **governed, real-time QA Team**:
1. **A plain-code QA Delivery Manager** (`LangGraph StateGraph`) coordinates fixed stages — **never** free-form agent chat.
2. **Four specialized AI roles** (Test Author, QA Reviewer, Triage Engineer, Release Reporter) each hold **one job**, strict Pydantic v2 contracts, and read-only tools.
3. **Only the Test Lab (Jenkins)** executes tests — keeping product source repos **read-only and untouched**.
4. **Generated tests land as Pull Requests** in **3 decoupled, stack-based test repositories** (`web-selenium`, `windows-desktop`, `api`).
5. **A 10-check deterministic harness + 5 golden benchmarks + CI regression gate** blocks weak, unsafe, placeholder, or secret-leaking outputs before Jenkins ever runs.

---

## 2. System Context & Enterprise Ecosystem (HLD)

```mermaid
flowchart LR
    DEV["Developer Push (GitHub / Git)"] -->|"HMAC-SHA256 Webhook"| TM
    QA["QA Engineer / Lead"] -->|"1-Click Web UI or CLI"| TM
    LEAD["Manager / Tech Lead"] -->|"Views HTML Report & KPIs"| PAGES["GitHub Pages Showcase / Reports"]
    EXT["External AI Assistants (Antigravity / Claude / Copilot)"] -->|"JSON-RPC 2.0 stdio"| MCP["testmate-mcp (Read-Only MCP)"]

    subgraph TM["Testmate Enterprise Core"]
        MGR["QA Delivery Manager (LangGraph StateGraph)"]
        CTX["Context Engine (Playbook + History + Dell Hooks)"]
        HRN["10-Check Deterministic Harness"]
        DB["Audit Log (SQLite -> Postgres)"]
    end

    MCP --> CTX
    MCP --> DB
    CTX -->|"Read-Only API / Git"| APP["Target Product Repos (Read-Only)"]
    CTX -.->|"Env-Gated VPN Hooks"| DELL["Dell Systems (Jira / ADO / Confluence / Artifactory)"]
    MGR -->|"Single LLMClient Interface"| LLM["LLM Backend (Ollama / vLLM / OpenAI / Anthropic / Gemini)"]
    MGR -->|"HTTP REST API"| LAB["Test Lab (Jenkins Clean Win11 / Web Agents)"]
    MGR -->|"PR Branch Only"| REPOS["3 Independent Test Repos (web-selenium, windows-desktop, api)"]
    LAB -->|"Results + Rerun Logs"| MGR
    MGR -->|"Autoescaped HTML + JSON"| PAGES
    QA -->|"Verdict: real_bug / flaky / wrong_diagnosis"| DB
```

---

## 3. The Real-Time QA Team & Agent Connections Map

| Team Role (Management View) | Code / Step ID | One Clear Job | Engine | Hard Safety Rule |
|---|---|---|---|---|
| **QA Delivery Manager** | `manager/workflow.py` | Coordinates stages, enforces contracts, caps rework at 2 rounds | Plain code (not AI) | Cannot improvise or skip gates |
| **Test Author** *(SDET)* | `write_tests` | Reads git diff + ranked context, writes pytest suite & plan | `strong` LLM (ReAct) | Never executes tests; never uses Playwright |
| **QA Reviewer** *(Senior QA)* | `review_tests` | Reviews suite against 10 automated checks; approves or returns fix list | `strong` LLM (ReAct) | Cannot bypass deterministic blockers; max 2 rounds |
| **QA Lead Sign-Off** | approval gate | Optional human green light before tests enter the Test Lab | Human | Stops cleanly without triggering Jenkins |
| **Test Lab** *(Build Runner)* | `run_jenkins` | Installs build on clean Windows/web agent, runs tests, reruns failures once | Jenkins (not AI) | Only role permitted to execute tests |
| **Triage Engineer** | `analyze_failures` | Groups root causes, separates lab failures from real bugs, flags flaky tests | `strong` LLM (ReAct) | Never drops `environment` or `flaky` flags |
| **Release Reporter** | `write_report` | Writes 30-second executive HTML report + JSON drill-down | `cheap` LLM + Jinja2 | Never invents numbers or raw HTML |

### How Roles Connect (No Free-Form Agent Chat)

```mermaid
flowchart TD
    TRIG["Trigger: 1-Click UI / CLI / HMAC Git Webhook"] --> MGR

    subgraph MGR["QA Delivery Manager (Deterministic LangGraph StateGraph)"]
        WT["1. Test Author (write_tests, strong LLM)"]
        RT["2. QA Reviewer (review_tests, strong LLM + 10 checks)"]
        LEAD["QA Lead Sign-Off (optional human approval)"]
        LAB["3. Test Lab (run_jenkins, Jenkins only)"]
        FA["4. Triage Engineer (analyze_failures, strong LLM + hard gates)"]
        RW["5. Release Reporter (write_report, cheap LLM + Jinja2)"]
        SKIP["Halt & Mark Downstream SKIPPED"]
    end

    WT -->|"Tests + plan + Handoff Card"| RT
    RT -->|"Rejected & loop < 2 (fix_list only)"| WT
    RT -->|"Rejected after 2 loops OR schema error"| SKIP
    RT -->|"Approved"| LEAD
    LEAD -->|"Rejected / timeout"| SKIP
    LEAD -->|"Approved"| LAB
    LAB -->|"JenkinsRunOutput + rerun once"| FA
    FA -->|"Root-cause groups + flaky list"| RW
    LAB -->|"Runtime error"| SKIP
    FA -->|"Schema error"| SKIP
    RW -->|"HTML + JSON"| DONE(["Executive QA Report"])
    SKIP --> DONE

    WT -.->|"StepRecord + cost"| LOG["Audit Log (SQLite)"]
    RT -.->|"StepRecord + cost"| LOG
    LAB -.->|"StepRecord + build #"| LOG
    FA -.->|"StepRecord + cost"| LOG
    RW -.->|"StepRecord + cost"| LOG
```

---

## 4. Agent ↔ Read-Only Tools Matrix (Strict Capability Boundaries)

Every specialist only receives the minimum read-only tools required for its job. **Execution and mutation sit completely outside the AI boundary.**

```mermaid
flowchart LR
    subgraph AGENTS["AI Specialist Roles"]
        A1["Test Author (strong LLM)"]
        A2["QA Reviewer (strong LLM)"]
        A3["Triage Engineer (strong LLM)"]
        A4["Release Reporter (cheap LLM)"]
    end

    subgraph TOOLS["Strictly Read-Only Tools (manager/agent_tools.py)"]
        T1["read_product_notes"]
        T2["read_repo_file (path-contained)"]
        T3["search_repo (max 15 hits)"]
        T4["validate_pytest_syntax (AST only)"]
        T5["check_test_policy"]
        T6["run_writer_scorecard (10 checks)"]
        T7["query_past_runs (RunLog read-only)"]
        T8["search_jenkins_log"]
    end

    subgraph BLOCKED["Hard Blocked from ALL Agents"]
        B1["pytest / shell / subprocess"]
        B2["git commit / git push / PR merge"]
        B3["Playwright imports"]
        B4["Raw .env / API secrets"]
    end

    A1 --> T1
    A1 --> T2
    A1 --> T3
    A1 --> T4
    A1 --> T5

    A2 --> T1
    A2 --> T2
    A2 --> T6

    A3 --> T1
    A3 --> T7
    A3 --> T8

    A4 -.->|"No tools needed (single-shot summary)"| JINJA["Jinja2 qa_report.html.j2 (autoescape)"]
    AGENTS -.->|"DENIED by code & AST gates"| BLOCKED
```

---

## 5. Inside One Specialist (Bounded ReAct Loop & Auto-Fallback)

```mermaid
stateDiagram-v2
    [*] --> SelectStrategy
    SelectStrategy --> SingleShot: single_shot or no tools
    SelectStrategy --> ReActLoop: auto or react

    state ReActLoop {
        [*] --> ModelThink
        ModelThink --> RunReadOnlyTool: emit tool_call
        RunReadOnlyTool --> ModelThink: append ToolMessage and log tool_trace
        ModelThink --> ValidateJSON: final AIMessage (recursion_limit 8)
    }

    ValidateJSON --> Accepted: passes Pydantic schema
    ValidateJSON --> StrictError: failure and strategy is react
    ValidateJSON --> AutoFallback: tool unsupported, recursion cap, or bad JSON (auto)

    AutoFallback --> SingleShot: carry tool observations + strict json_schema
    SingleShot --> Accepted: passes Pydantic schema (sum token usage)
    SingleShot --> StrictError: invalid JSON or contract error

    Accepted --> [*]
    StrictError --> [*]
```

- **Why this matters:** Strong models (`qwen2.5:3b`, OpenAI, Anthropic, Gemini) actively verify notes, AST syntax, policy, and logs before replying. Smaller or non-tool endpoints (`tinyllama`) never crash the pipeline in `"auto"` mode — they log `system:fallback` to `.testmate/traces/<run_id>.json` and retry once with strict `json_schema`.

---

## 6. MCP Server (`testmate-mcp`) Architecture & Connection Flow

`mcp_server/server.py` is a **zero-dependency JSON-RPC 2.0 stdio server** that exposes Testmate's read-only intelligence to any enterprise coding assistant or agent IDE.

```mermaid
sequenceDiagram
    participant Client as MCP Client (Antigravity / Claude / VS Code)
    participant Server as testmate-mcp (mcp_server/server.py)
    participant Prod as Product Profiles & Repo Fetcher
    participant Ctx as Context Retriever Engine
    participant Log as SQLite RunLogStore
    participant Bench as Quality Benchmarks (evals/score.py)

    Client->>Server: initialize (protocolVersion 2024-11-05)
    Server-->>Client: serverInfo testmate-mcp v2.0.0
    Client->>Server: notifications/initialized
    Client->>Server: tools/list
    Server-->>Client: 6 strictly read-only tool schemas

    Client->>Server: tools/call testmate_list_products
    Server->>Prod: list_products() + resolve_tests_repo()
    Prod-->>Server: products + tags + destination repos
    Server-->>Client: JSON result (isError false)

    Client->>Server: tools/call testmate_inspect_repo (repo_url)
    Server->>Prod: fetch_repo_context()
    Prod-->>Server: detected frameworks + stack + latest commit diff
    Server-->>Client: JSON result

    Client->>Server: tools/call testmate_retrieve_context (query, product_id)
    Server->>Ctx: retrieve_context_bundle()
    Ctx-->>Server: ranked Playbook + QA verdicts + Dell hooks
    Server-->>Client: JSON result

    Client->>Server: tools/call testmate_list_runs (tag)
    Server->>Log: list_runs(limit, tag)
    Log-->>Server: tagged Audit Log records
    Server-->>Client: JSON result

    Client->>Server: tools/call testmate_run_benchmarks
    Server->>Bench: run_evals(mode mock)
    Bench-->>Server: 5/5 benchmark scorecard (avg 1.00)
    Server-->>Client: JSON result
```

| MCP Tool Exposed | Read-Only? | What It Returns |
|---|---|---|
| `testmate_list_products` | Yes | Configured products, tags, and independent PR test repo URLs |
| `testmate_inspect_repo` | Yes | Auto-detected frameworks, recommended stack, latest commit & diff |
| `testmate_retrieve_context` | Yes | Ranked Team Playbook sections, QA verdicts & Dell connector status |
| `testmate_list_runs` | Yes | Recent Audit Log runs (filterable by `product:` / `stack:` tag) |
| `testmate_enterprise_readiness` | Yes | Active retrievers & Dell connector booleans (zero raw secrets) |
| `testmate_run_benchmarks` | Yes | Runs 5 mock Quality Benchmarks and returns the JSON scorecard |

---

## 7. Modular Context Retrieval Pipeline (Zero Vector DB)

```mermaid
flowchart LR
    Q["Query (Git Diff / Failure Log / Test IDs)"] --> R1
    Q --> R2
    Q --> R3

    subgraph SOURCES["Pluggable ContextRetriever Protocol (manager/context_retriever.py)"]
        R1["PlaybookRetriever (notes/ + products/<id>/notes/ keyword-ranked sections)"]
        R2["FeedbackHistoryRetriever (SQLite QA verdicts + related past failures)"]
        R3["DellEnterpriseRetriever (env-gated: Jira / ADO / Confluence / Artifactory)"]
    end

    R1 -->|"Mandatory rules (+10 boost) + matching sections"| RANK["Rank & Deduplicate by Relevance Score"]
    R2 -->|"Human corrections & past mistakes"| RANK
    R3 -.->|"Active only inside Dell VPN env"| RANK

    RANK --> PACK["6,000-Char Budget Packer (drops low-relevance noise)"]
    PACK --> BUNDLE["ContextBundle (sourced snippets + dropped_count)"]
    BUNDLE --> PROMPT["Injected into Test Author & Triage Engineer Prompts"]
```

---

## 8. Deterministic 10-Check Harness & Bounded Rework Gate

```mermaid
flowchart TD
    DRAFT["Test Author Output (JSON)"] --> SCHEMA{"Pydantic Extra-Forbid Schema OK?"}
    SCHEMA -->|"No"| FAIL_SCHEMA["StepSchemaError (Fail immediately, log input + field)"]
    SCHEMA -->|"Yes"| POLICY{"Path & Playwright Safety OK?"}
    POLICY -->|"No"| FAIL_POL["Reject & Halt"]
    POLICY -->|"Yes"| SCORE["10-Check Deterministic Scorecard (AST + Regex, zero LLM)"]

    subgraph TEN["10 Mandatory Checks (manager/test_writer_eval.py)"]
        C1["1. valid_python_syntax"]
        C2["2. has_test_functions (no test_example)"]
        C3["3. has_real_assertions (no assert True)"]
        C4["4. no_playwright (Selenium only)"]
        C5["5. no_test_runner_calls (no subprocess)"]
        C6["6. stack_matches_target"]
        C7["7. diff_grounded"]
        C8["8. handoff_sourced"]
        C9["9. no_unfilled_placeholders"]
        C10["10. no_hardcoded_secrets"]
    end

    SCORE --> TEN
    TEN --> REV["QA Reviewer LLM + _enforce_deterministic_review()"]
    REV -->|"Any blocker check failed: force approved = False"| LOOP{"review_loops < 2?"}
    LOOP -->|"Yes"| RETRY["Return structured fix_list to Test Author"]
    LOOP -->|"No (2 fix rounds exhausted)"| HALT["Halt Run & Mark Downstream SKIPPED"]
    REV -->|"All 10 checks pass & LLM approves"| APPROVE["Proceed to QA Lead Sign-Off / Test Lab"]
```

---

## 9. Independent Multi-Repo Routing & PR Publishing Flow

```mermaid
flowchart LR
    APP["Source Product Repo (READ-ONLY — never modified)"] --> DETECT["repo_fetcher.py (Auto-Detect Framework & Stack)"]
    DETECT --> ROUTER["test_repo_router.py (resolve_tests_repo + build_run_tags)"]

    ROUTER -->|"web / hybrid (selenium)"| R_WEB["koushiksr/testmate-tests-web-selenium"]
    ROUTER -->|"desktop (pywinauto)"| R_DESK["koushiksr/testmate-tests-windows-desktop"]
    ROUTER -->|"api (requests / httpx)"| R_API["koushiksr/testmate-tests-api"]

    subgraph PRFLOW["Safe Per-Run PR Workflow (never pushes to main)"]
        BR["Create branch: testmate/<product_id>/<run_id>"]
        COPY["Copy approved *.py + TESTMATE_META.json into tests/<product_id>/"]
        PUSH["git push -u origin <branch>"]
        PR["gh pr create --base main (QA reviews & merges)"]
    end

    R_WEB --> PRFLOW
    R_DESK --> PRFLOW
    R_API --> PRFLOW
    PRFLOW --> LOG["Save tests_repo + pushed_branch + pr_url in SQLite RunLog"]
```

Every run is categorized with `product:<id>` and `stack:<tool>` tags stored in SQLite (`product_id`, `tags_json`, `tests_repo`, `pushed_branch`, `pr_url` with automatic `ALTER TABLE` migration for older databases).

---

## 10. Test Lab (Jenkins), Env vs. Flaky Triage & Report Flow

```mermaid
flowchart TD
    START(["run_jenkins (Test Lab)"]) --> CFG{"JENKINS_URL configured?"}
    CFG -->|"No"| STUB["Dry-run stub build #101"]
    CFG -->|"Yes"| TRIG["POST /buildWithParameters (TEST_BRANCH)"]
    TRIG --> POLL["Poll build + fetch consoleText & testReport"]
    POLL --> CLS["classify_jenkins_result()"]

    CLS --> ENV{"environment_ok?"}
    ENV -->|"False (msiexec / launch / agent)"| ENV_OUT["Mark environment_stage; skip rerun (do NOT file product bugs)"]
    ENV -->|"True & failures == 0"| GREEN["0 failures"]
    ENV -->|"True & failures > 0"| RERUN["Rerun ONLY_TESTS exactly once"]

    RERUN --> CMP{"Passed on rerun?"}
    CMP -->|"Yes"| FLAKY["rerun_status = passed -> flaky_from_rerun"]
    CMP -->|"No"| REAL["rerun_status = failed -> persistent failure"]

    STUB --> FA
    ENV_OUT --> FA
    GREEN --> FA
    FLAKY --> FA
    REAL --> FA

    FA["Triage Engineer (strong LLM + deterministic env/flaky hard gates)"] --> RW["Release Reporter (cheap LLM summary only)"]
    RW --> JINJA["Jinja2 qa_report.html.j2 (autoescape=True)"]
    JINJA --> OUT["Save .testmate/reports/<run_id>.html + .json drill-down"]
```

---

## 11. End-to-End Sequence Diagram (One Complete Run)

```mermaid
sequenceDiagram
    actor User as QA Engineer / Git Push
    participant UI as FastAPI Dashboard (ui/app.py)
    participant Fetch as Repo Auto-Fetcher
    participant Mgr as QA Delivery Manager (LangGraph)
    participant Ctx as Context Retriever
    participant Writer as Test Author (ReAct)
    participant Rev as QA Reviewer (ReAct + 10 checks)
    actor Lead as QA Lead Sign-Off
    participant Lab as Test Lab (Jenkins)
    participant Tri as Triage Engineer (ReAct)
    participant Rep as Release Reporter (Jinja2)
    participant DB as Audit Log (SQLite)

    User->>UI: Select product & click Start QA Team Run
    UI->>Fetch: fetch_repo_context()
    Fetch-->>UI: latest commit, diff, frameworks, stack
    UI->>Mgr: run_workflow(RunRequest, ProductProfile)
    Mgr->>DB: create_run (run_id, tags, tests_repo)

    Mgr->>Ctx: retrieve_context_bundle(diff, notes, store)
    Ctx-->>Mgr: ranked ContextBundle (max 6000 chars)
    Mgr->>Writer: diff + context bundle
    Writer-->>Mgr: pytest files + Handoff Card

    loop Up to 2 rework rounds
        Mgr->>Rev: files + diff + 10-check gate
        Rev-->>Mgr: fix_list OR approved + Handoff Card
        opt Rejected and loops under 2
            Mgr->>Writer: fix_list only (no raw chat)
            Writer-->>Mgr: updated pytest files
        end
    end

    opt require_human_approval == true
        Mgr->>Lead: Pause via threading.Event (UI banner)
        Lead-->>Mgr: Approve / Reject
    end

    Mgr->>Lab: Trigger approved tests (+ rerun failures once)
    Lab-->>Mgr: build results + env_ok + flaky_from_rerun
    Mgr->>Tri: failures + console log + context bundle
    Tri-->>Mgr: root-cause groups + flaky flags (hard-gated)
    Mgr->>Rep: groups + counts
    Rep-->>Mgr: autoescaped HTML + JSON drill-down
    Mgr->>DB: finish_run + save tool_trace JSON
    UI-->>User: Live timeline, tool trace, report iframe & Push PR button
```

---

## 12. Continuous Improvement & CI Benchmark Loop

```mermaid
flowchart LR
    RPT["HTML / JSON QA Report"] --> VERDICT["Manual QA Verdict (real_bug / flaky / wrong_diagnosis)"]
    VERDICT --> FDB["SQLite feedback table"]
    FDB -->|"Automatic next run"| HIST["FeedbackHistoryRetriever (live prompt context)"]
    FDB -.->|"Human curates & approves"| GOLDEN["evals/cases/*.json (5 golden cases) + notes/*.md"]
    PV["New Prompt Version (prompts/<agent>/v2.md)"] --> BENCH["testmate-evals (--mode mock|live --prompt-version v2)"]
    GOLDEN --> BENCH
    BENCH --> CI["GitHub Actions CI (.github/workflows/ci.yml: ruff + pytest + --min-score 1.0)"]
    CI -->|"Score >= threshold"| PROMOTE["Promote prompt / model safely"]
    CI -->|"Score < threshold"| BLOCK["Block PR merge automatically"]
```

---

## 13. Dell Enterprise Readiness (Zero Code Changes to Onboard)

- **Pluggable `ContextRetriever` Protocol (`manager/context_retriever.py`):**
  - `PlaybookRetriever` — **active** (BM25-lite section ranking over `notes/` + `products/<id>/notes/`)
  - `FeedbackHistoryRetriever` — **active** (pulls QA verdicts & related past failures from SQLite RunLog)
  - `DellEnterpriseRetriever` — **env-configured hook** for internal `DELL_JIRA_URL`, `DELL_ADO_URL`, `DELL_CONFLUENCE_URL`, `DELL_ARTIFACTORY_URL` (cleanly dormant outside Dell's network)
- **Read-Only MCP Server (`mcp_server/server.py`, CLI: `testmate-mcp`):** Exposes all 6 read-only tools over JSON-RPC 2.0 stdio.
- **Reusable Onboarding Skill (`skills/testmate-qa/SKILL.md`):** Standard runbook for onboarding new products, evolving versioned prompts, and running Quality Benchmarks.
- **Dell Windows Client Template (`products/dell_windows_template/`):** Pre-configured `pywinauto` (`backend="uia"`) profile with `require_human_approval: true`, Win11 clean Jenkins label, known `msiexec` `1603`/`1618` environment failure signatures, and routing to `testmate-tests-windows-desktop` (zero proprietary data or secrets).

---

## 14. Codebase Issue Audit — Root Causes & Fixes Implemented

| # | Issue Identified | Root Cause | Concrete Fix |
|---|---|---|---|
| 1 | Prompt bloat & irrelevant context | `_live_specs` dumped every Markdown note file wholesale | Added `PlaybookRetriever` + `FeedbackHistoryRetriever` with 6,000-char budget (`manager/context_retriever.py`) |
| 2 | Template filename leak (`test_<feature_name>.py`) | `test_writer_eval.py` lacked placeholder & secret regex checks | Expanded harness from **8 → 10 deterministic checks** (`no_unfilled_placeholders`, `no_hardcoded_secrets`) |
| 3 | Past QA verdicts not fed back into prompts | `feedback` table stored verdicts but specialists never saw them | `FeedbackHistoryRetriever` injects human verdicts automatically |
| 4 | Incomplete benchmark coverage | Only 3 eval cases; no Windows desktop or `test_reviewer` case; no CI gate | Added 2 golden cases (**5 total**), `test_reviewer` scoring, `--min-score`, and `.github/workflows/ci.yml` |
| 5 | UI model override raised `TypeError` | `create_llm_client()` lacked optional `model=` keyword | Fixed in `llm/config.py` (`7367cb0`) |
| 6 | Too many manual UI fields | Users had to paste diffs, refs, and frameworks | Added `manager/repo_fetcher.py` + 1-click UI (`01422c4`) |
| 7 | Risk of polluting product source repos | Single-repo commit strategy risked app CI & permissions | Added 3 decoupled stack repos + PR-only `test_repo_router.py` + SQLite tags & migration (`01422c4`) |
| 8 | No MCP interface or Dell template | Context trapped inside Python modules | Added `mcp_server/server.py`, `skills/testmate-qa/SKILL.md`, `products/dell_windows_template/` |
| 9 | Weak local 1B model baseline | `tinyllama` (1B) scored `0.54` avg and lacked tool support | Pulled `qwen2.5:3b` (tools-capable, fits 8 GB RAM) + `"auto"` fallback; **use internal 32B+/frontier model for production** |
| 10 | Open note: LangGraph 1.3 deprecation warning | `langgraph.prebuilt.create_react_agent` points to `langchain.agents.create_agent` | Tracked honestly; migration deferred until full `langchain` dependency is desired |

---

## 15. Phased Enterprise Rollout Plan & KPIs

| Phase | Scope | Exit Criteria |
|---|---|---|
| **Phase 0 — Sandbox Pilot (Now)** | 3 public sandbox test repos, GitHub Pages showcase, local `qwen2.5:3b`, CI regression gate (`--min-score 1.0`) | All unit tests (`61 passed`), lint, and `5/5` mock benchmarks green |
| **Phase 1 — Shadow Mode (2 Weeks)** | 1 Dell Windows client + 1 web app with internal strong LLM (`LLM_BASE_URL`) and `require_human_approval: true` | **≥ 85%** live benchmark score; zero secret/Playwright leaks; QA Lead approves generated PRs |
| **Phase 2 — PR Auto-Pilot (4 Weeks)** | HMAC Git webhooks + Jenkins clean Win11 agents + Postgres `RunLogStore` | Faster triage; flaky tests auto-tagged after rerun-once |
| **Phase 3 — Dell Multi-Product Scale** | Clone `products/dell_windows_template/` across product teams + enable read-only Jira/ADO/Confluence/Artifactory adapters inside Dell VPN | `< 15 min` onboarding per product; shared Audit Log cost tracking; prompt upgrades gated by `--min-score` |

### Key Metrics to Report to Leadership
- **First-Pass Gate Rate:** % of `Test Author` drafts passing all 10 deterministic checks on attempt 1 (zero rework).
- **Live Benchmark Score:** Average `testmate-evals --mode live` score tracked per prompt version (`v1` vs `v2`) and model.
- **Triage Accuracy:** % of `Triage Engineer` classifications confirmed by manual QA verdicts (`real_bug` / `flaky` / `wrong_diagnosis`).
- **False Bug Prevention:** Count of `environment` (install/launch/agent) failures stopped from becoming false product tickets.
- **Cost & Latency per Run:** Exact tokens and USD cost per step in SQLite/Postgres `RunLogStore`.

---

## 16. 3-Minute Live Demo Script for Management

1. **Open the GitHub Pages Showcase (30s):** https://koushiksr.github.io/Quorum_test_mate/ — walk through **Meet the QA Team**, select `ai_job_bot` to demonstrate live framework auto-detection (`Next.js` → `testmate-tests-web-selenium`), and filter runs by `stack:` tags.
2. **Show the Independent Test Repos (30s):** Open `testmate-tests-web-selenium`, `testmate-tests-windows-desktop`, and `testmate-tests-api` — highlight zero risk to developer source repos and PR-only flow.
3. **Run the Harness Live in Terminal (60s):**
   ```bash
   uv run testmate-evals --mode mock --min-score 1.0
   uv run pytest -q
   uv run testmate-run --product dell_windows_template --fail-step review_tests --fail-mode reject --watch
   ```
4. **Show the Live 1-Click Dashboard & MCP Readiness (60s):**
   ```bash
   uv run testmate-ui --host 127.0.0.1 --port 8000 --allow-unsigned
   ```
   Show `http://127.0.0.1:8000` (auto-detected context, tag filters, **QA Lead Sign-Off**, **Push Tests as PR**) and note `uv run testmate-mcp` for connecting coding assistants via read-only MCP.

---

## Folder Layout

- `manager/` — Unified LangGraph `StateGraph` (`workflow.py`), live specialist bindings + bounded ReAct loop + Jinja2 report rendering (`agent_steps.py`), strictly read-only LangChain tools (`agent_tools.py`), modular context retriever (`context_retriever.py`), repo auto-fetcher (`repo_fetcher.py`), independent test-repo router & PR publisher (`test_repo_router.py`), external prompt loader (`prompts.py`), multi-product profile loader (`products.py`), deterministic Test Writer scorecard (`test_writer_eval.py`), step runner (`runner.py`), retry rules (`retry.py`), schema validation (`validation.py`), LangSmith tracing config (`tracing.py`), LangGraph Studio entrypoints (`studio.py`), read-only notes loader (`notes.py`), placeholder steps (`steps.py`), manual CLI (`cli.py`), single-step writer CLI (`write_tests_cli.py`), and Git webhook server (`webhook.py`).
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
- `mcp_server/` — Zero-dependency JSON-RPC 2.0 stdio MCP server (`server.py`, CLI `testmate-mcp`) exposing 6 strictly read-only context & benchmark tools.
- `skills/` — Reusable onboarding skill (`testmate-qa/SKILL.md`) for Dell/enterprise product teams.
- `docs/` — Static GitHub Pages interactive showcase (`index.html`, `data.json`, `.nojekyll`).
- `.github/workflows/ci.yml` — Automated `ruff`, `pytest`, and `testmate-evals --mode mock --min-score 1.0` CI gate.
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

### Read-Only MCP Server (`testmate-mcp`)

```bash
uv run testmate-mcp
```

Exposes 6 read-only JSON-RPC 2.0 stdio tools (`testmate_list_products`, `testmate_inspect_repo`, `testmate_retrieve_context`, `testmate_list_runs`, `testmate_enterprise_readiness`, `testmate_run_benchmarks`).

### CI Regression Gate

```bash
uv run testmate-evals --mode mock --min-score 1.0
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
