# Testmate Enterprise — Executive & Technical Brief (Master Document)

> **Purpose:** One single Markdown document to brief **Engineering Management** and **Technical Leads** on how Testmate operates like a real-time AI QA Team, why its deterministic harness delivers higher reliability and lower risk than ad-hoc AI scripts, how it plugs cleanly into **Dell's multi-product engineering ecosystem** (Windows desktop, web, and API), and what we audited, fixed, and verified.
>
> - **Interactive Showcase (GitHub Pages):** https://koushiksr.github.io/Quorum_test_mate/
> - **Source Repository:** https://github.com/koushiksr/Quorum_test_mate
> - **Deep Specs:** [ARCHITECTURE.md](ARCHITECTURE.md) · [AGENT_ORCHESTRATION.md](AGENT_ORCHESTRATION.md) · [skills/testmate-qa/SKILL.md](skills/testmate-qa/SKILL.md)

---

## 1. Executive Summary (30-Second Pitch)

Every code change creates manual regression overhead across desktop, web, and API products — and naive "AI agent" demos fail in enterprise settings because they hallucinate, loop forever, leak secrets, or run unsafe commands directly against production repos.

**Testmate** solves this by modeling automation as a **governed, real-time QA Team**:
1. **A plain-code QA Delivery Manager** (`LangGraph StateGraph`) coordinates fixed stages — **never** free-form agent chat.
2. **Four specialized AI roles** (Test Author, QA Reviewer, Triage Engineer, Release Reporter) each hold **one job**, strict Pydantic v2 contracts, and read-only tools.
3. **Only the Test Lab (Jenkins)** executes tests — keeping product source repos **read-only and untouched**.
4. **Generated tests land as Pull Requests** in **3 decoupled, stack-based test repositories** (`web-selenium`, `windows-desktop`, `api`).
5. **A 10-check deterministic harness + 5 golden benchmarks + CI regression gate** blocks weak, unsafe, placeholder, or secret-leaking outputs mathematically before Jenkins ever runs.

---

## 2. The Real-Time QA Team Model (Same Names Everywhere)

| Team Role (Management View) | Code / Step ID | One Clear Job | Engine | Hard Safety Rule |
|---|---|---|---|---|
| **QA Delivery Manager** | `manager/workflow.py` | Coordinates stages, enforces contracts, caps rework at 2 rounds | Plain code *(not AI)* | Cannot improvise or skip gates |
| **Test Author** *(SDET)* | `write_tests` | Reads git diff + ranked context, writes pytest suite & plan | `strong` LLM *(ReAct)* | Never executes tests; never uses Playwright |
| **QA Reviewer** *(Senior QA)* | `review_tests` | Reviews suite against 10 automated checks; approves or returns fix list | `strong` LLM *(ReAct)* | Cannot bypass deterministic blockers; max 2 rounds |
| **QA Lead Sign-Off** | approval gate | Optional human green light before tests enter the Test Lab | **Human** | Stops cleanly without triggering Jenkins |
| **Test Lab** *(Build Runner)* | `run_jenkins` | Installs build on clean Windows/web agent, runs tests, reruns failures once | **Jenkins** *(not AI)* | Only role permitted to execute tests |
| **Triage Engineer** | `analyze_failures` | Groups root causes, separates lab failures from real bugs, flags flaky tests | `strong` LLM *(ReAct)* | Never drops `environment` or `flaky` flags |
| **Release Reporter** | `write_report` | Writes 30-second executive HTML report + JSON drill-down | `cheap` LLM + Jinja2 | Never invents numbers or raw HTML |

---

## 3. Core Architecture & Modular Context Flow

```mermaid
flowchart TD
    TRIG["Trigger: 1-Click UI / CLI / HMAC Git Webhook / MCP Client"] --> MGR

    subgraph CTX["Modular Read-Only Context Engine (manager/context_retriever.py)"]
        FETCH["Repo Auto-Fetcher (GitHub API / Local Git)"]
        PB["Playbook Retriever (Ranked Markdown Sections)"]
        FB["QA Feedback & Failure History Retriever (SQLite RunLog)"]
        ENT["Dell Enterprise Connector Hooks (Jira / ADO / Confluence / Artifactory)"]
        MCP["Read-Only MCP Server (testmate-mcp, JSON-RPC stdio)"]
    end

    CTX --> MGR

    subgraph MGR["QA Delivery Manager (LangGraph StateGraph)"]
        WT["1. Test Author (write_tests)"]
        RT["2. QA Reviewer (review_tests + 10-check gate)"]
        GATE["QA Lead Sign-Off (optional)"]
        LAB["3. Test Lab (Jenkins only + rerun once)"]
        FA["4. Triage Engineer (analyze_failures + hard gates)"]
        RW["5. Release Reporter (cheap summary + Jinja2)"]
    end

    WT -->|"Handoff Card"| RT
    RT -->|"Fix list (max 2 rounds)"| WT
    RT -->|"Approved"| GATE --> LAB --> FA --> RW

    LAB -.->|"Approved tests via PR branch"| REPOS["3 Independent Test Repos (web-selenium, windows-desktop, api)"]
    RW --> OUT["Autoescaped HTML + JSON QA Report"]
    OUT --> QA["Manual QA Team"] -->|"Verdict: real_bug / flaky / wrong_diagnosis"| FB
```

### Independent Multi-Repository Topology (Zero Risk to App Repos)

| Test Repository | Stack | Scope |
|---|---|---|
| `koushiksr/testmate-tests-web-selenium` | `pytest` + `Selenium` + `requests` | Web & hybrid apps (e.g., Next.js, React, Capacitor) |
| `koushiksr/testmate-tests-windows-desktop` | `pytest` + `pywinauto` (`uia`) | Windows desktop clients (e.g., Dell template) |
| `koushiksr/testmate-tests-api` | `pytest` + `requests` + `httpx` | Backend / REST API services |

Every run is automatically tagged with `product:<id>` + `stack:<tool>` in SQLite, filterable in the dashboard, and pushed only to branch `testmate/<product_id>/<run_id>` as a Pull Request — **never directly to `main` and never into developer source repos**.

---

## 4. Why This Harness Achieves Higher First-Pass Probability

Most AI test generators fail silently because they rely on prompt hope alone. Testmate stacks **seven independent reliability layers**:

| Layer | What It Guarantees | Where Implemented |
|---|---|---|
| 1. **Ranked Context Retrieval** | Feeds only top-scoring Playbook sections + recent QA Lead verdicts inside a 6,000-char budget instead of dumping noisy full folders | `manager/context_retriever.py` |
| 2. **Bounded Read-Only ReAct + Fallback** | Strong models inspect notes, repo files, AST syntax, logs, and history (max 8 steps); `"auto"` mode falls back to strict `json_schema` preserving tool findings if JSON formatting slips | `manager/agent_steps.py`, `manager/agent_tools.py`, `llm/react_model.py` |
| 3. **Strict Pydantic v2 Contracts** | Every step input/output uses `extra="forbid"`; malformed outputs halt immediately naming step, input, and exact field error | `models/contracts.py`, `manager/validation.py` |
| 4. **10-Check Deterministic Gate** | Zero-LLM AST & regex scorecard enforced *both* standalone and inside **QA Reviewer** (cannot be overruled by LLM approval) | `manager/test_writer_eval.py` |
| 5. **Bounded 2-Round Rework Loop** | Structured `fix_list` routes back to **Test Author** at most twice; then halts cleanly and marks downstream steps `SKIPPED` | `manager/workflow.py` |
| 6. **Env vs. Flaky Separation** | Clean-agent install/launch/agent errors never get misfiled as product bugs; failures are rerun once to verify flakiness deterministically | `jenkins/client.py`, `manager/agent_steps.py` |
| 7. **CI Regression Gate (`--min-score`)** | GitHub Actions runs `ruff`, `pytest`, and `testmate-evals --mode mock --min-score 1.0` on every push and PR | `.github/workflows/ci.yml`, `evals/score.py` |

### The 10 Deterministic Checks on Every Generated Test Suite
1. `valid_python_syntax` (AST parse — zero execution)
2. `has_test_functions` (real `def test_*`, blocks `test_example`)
3. `has_real_assertions` (blocks `assert True` / `assert x == x`)
4. `no_playwright` (enforces Selenium policy)
5. `no_test_runner_calls` (blocks `subprocess` / `os.system`)
6. `stack_matches_target` (`pywinauto` for desktop, `selenium` for web, `requests`/`httpx` for API)
7. `diff_grounded` (must reference actual identifiers/routes from the git diff)
8. `handoff_sourced` (every handoff claim cites a concrete source without `<...>`)
9. `no_unfilled_placeholders` *(new)* — blocks `<feature_name>` paths and `<your_url>` / `<selector>` content leaks
10. `no_hardcoded_secrets` *(new)* — blocks API keys, tokens, and hardcoded passwords before commit

---

## 5. Dell Enterprise Readiness (Connectors, MCP, Skills & Onboarding)

We intentionally avoided adding extra uncontrolled LLM "context agents." Instead, **context retrieval is deterministic, modular, and exposed both internally (to the QA Team) and externally (via MCP)**:

- **Pluggable `ContextRetriever` Protocol (`manager/context_retriever.py`):**
  - `PlaybookRetriever` — **active** (BM25-lite section ranking over `notes/` + `products/<id>/notes/`)
  - `FeedbackHistoryRetriever` — **active** (pulls QA verdicts & related past failures from SQLite RunLog)
  - `DellEnterpriseRetriever` — **env-configured hook** for internal `DELL_JIRA_URL`, `DELL_ADO_URL`, `DELL_CONFLUENCE_URL`, `DELL_ARTIFACTORY_URL` (cleanly dormant outside Dell's network; ready for internal VPN adapters without changing the orchestrator)
- **Read-Only MCP Server (`mcp_server/server.py`, CLI: `testmate-mcp`):**
  - Zero-dependency JSON-RPC 2.0 stdio server exposing 6 strictly read-only tools: `testmate_list_products`, `testmate_inspect_repo`, `testmate_retrieve_context`, `testmate_list_runs`, `testmate_enterprise_readiness`, and `testmate_run_benchmarks`.
  - Allows any internal coding agent (Antigravity, Claude, VS Code Copilot) to query Testmate context safely.
- **Reusable Onboarding Skill (`skills/testmate-qa/SKILL.md`):**
  - Standard runbook for onboarding new products, evolving versioned prompts, connecting enterprise env vars, and calling `testmate-mcp`.
- **Dell Windows Client Template (`products/dell_windows_template/`):**
  - Pre-configured `pywinauto` (`backend="uia"`) profile with `require_human_approval: true`, clean Windows 11 Jenkins label, known `msiexec` `1603`/`1618` environment failure signatures, and routing to `testmate-tests-windows-desktop`. *(Contains zero proprietary Dell data or secrets.)*

---

## 6. Codebase Issue Audit — Root Causes & Fixes Implemented

| # | Issue Identified | Root Cause | Concrete Fix |
|---|---|---|---|
| 1 | Prompt bloat & irrelevant context | `_live_specs` dumped every Markdown note file wholesale into prompts | Added `PlaybookRetriever` + `FeedbackHistoryRetriever` with 6,000-char budget (`manager/context_retriever.py`) |
| 2 | Template filename leak (`test_<feature_name>.py`) | `test_writer_eval.py` lacked placeholder & secret regex checks | Expanded harness from **8 → 10 deterministic checks** (`no_unfilled_placeholders`, `no_hardcoded_secrets`) |
| 3 | Past QA verdicts not fed back into prompts | `feedback` table stored verdicts but specialists never saw them | `FeedbackHistoryRetriever` injects recent human verdicts (`real_bug`, `flaky`, `wrong_diagnosis`) automatically |
| 4 | Incomplete benchmark coverage | Only 3 eval cases; no Windows desktop (`pywinauto`) or `test_reviewer` case; no CI score gate | Added `windows_desktop_pywinauto.json` & `reviewer_blocks_playwright.json` (**5 total cases**), `test_reviewer` scoring, `--min-score`, and `.github/workflows/ci.yml` |
| 5 | UI model override raised `TypeError` | `create_llm_client()` lacked optional `model=` keyword | Fixed in `llm/config.py` (`7367cb0`) |
| 6 | Too many manual UI fields | Users had to paste diffs, refs, and frameworks | Added `manager/repo_fetcher.py` + 1-click UI with collapsed Advanced Overrides (`01422c4`) |
| 7 | Risk of polluting product source repos | Single-repo commit strategy risked app CI & permissions | Added 3 decoupled stack-based repos + PR-only `test_repo_router.py` + SQLite tags & migration (`01422c4`) |
| 8 | No MCP interface or Dell template | Context trapped inside Python modules | Added `mcp_server/server.py` (`testmate-mcp`), `skills/testmate-qa/SKILL.md`, and `products/dell_windows_template/` |
| 9 | Weak local 1B model baseline | `tinyllama` (1B) scored `0.54` avg on live evals and lacks tool support | Pulled `qwen2.5:3b` (tools-capable, fits 8 GB RAM) + kept `"auto"` fallback; **production should use an internal 32B+/frontier model via `LLM_BASE_URL`** |
| 10 | Open note: LangGraph 1.3 deprecation warning | `langgraph.prebuilt.create_react_agent` deprecated in favor of `langchain.agents.create_agent` | Tracked honestly; migration deferred to avoid adding full `langchain` dependency before needed |

---

## 7. Phased Enterprise Rollout Plan & KPIs

| Phase | Scope | Exit Criteria |
|---|---|---|
| **Phase 0 — Sandbox Pilot (Now)** | 3 public sandbox test repos, GitHub Pages showcase, local `qwen2.5:3b`, CI regression gate (`--min-score 1.0`) | All unit tests, lint, and 5/5 mock benchmarks green |
| **Phase 1 — Shadow Mode (2 Weeks)** | Point at 1 Dell Windows client + 1 web app with internal strong LLM (`LLM_BASE_URL`) and `require_human_approval: true` | **≥ 85%** live benchmark score; zero secret/Playwright leaks; QA Lead approves generated PRs |
| **Phase 2 — PR Auto-Pilot (4 Weeks)** | Wire HMAC Git webhooks + Jenkins clean Win11 agents + Postgres `RunLogStore` | Mean triage time reduced; flaky tests auto-tagged after rerun-once |
| **Phase 3 — Dell Multi-Product Scale** | Clone `products/dell_windows_template/` across product teams + enable read-only Jira/ADO/Confluence/Artifactory adapters inside Dell VPN | Self-service onboarding (< 15 min/product), shared Audit Log cost tracking, quarterly prompt version upgrades gated by `--min-score` |

### Key Metrics to Track for Leadership
- **First-Pass Gate Rate:** % of `Test Author` drafts passing all 10 deterministic checks on attempt 1 (no rework round).
- **Live Benchmark Score:** Average `testmate-evals --mode live` score tracked per prompt version (`v1` vs `v2`) and model.
- **Triage Accuracy:** % of `Triage Engineer` classifications confirmed by manual QA verdicts (`real_bug` vs `flaky` vs `wrong_diagnosis`).
- **False Bug Prevention:** Count of `environment` (install/launch/agent) failures stopped from becoming false product tickets.
- **Cost & Latency per Run:** Exact tokens and USD cost logged per step inside SQLite/Postgres `RunLogStore`.

---

## 8. 3-Minute Live Demo Script for Management

1. **Open the GitHub Pages Showcase (30s):** https://koushiksr.github.io/Quorum_test_mate/ — walk through **Meet the QA Team**, click `ai_job_bot` to show live framework auto-detection (`Next.js` → `testmate-tests-web-selenium`), and filter historical runs by `stack:` tags.
2. **Show the Independent Test Repos (30s):** Open `testmate-tests-web-selenium`, `testmate-tests-windows-desktop`, and `testmate-tests-api` — emphasize zero risk to developer source repos and PR-only flow.
3. **Run the Harness Live in Terminal (60s):**
   ```bash
   uv run testmate-evals --mode mock --min-score 1.0
   uv run pytest -q
   uv run testmate-run --product dell_windows_template --fail-step review_tests --fail-mode reject --watch
   ```
   Show the bounded 2-round rework loop halting cleanly with full Audit Log visibility.
4. **Show the Live 1-Click Dashboard & MCP Readiness (60s):**
   ```bash
   uv run testmate-ui --host 127.0.0.1 --port 8000 --allow-unsigned
   ```
   Show `http://127.0.0.1:8000` (auto-detected context, tag filters, **QA Lead Sign-Off**, **Push Tests as PR**) and mention `uv run testmate-mcp` for connecting coding assistants via read-only MCP.
