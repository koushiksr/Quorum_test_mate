# Testmate — Meet the AI QA Team ("The Brain")

Instead of explaining Testmate as scripts and graphs, think of it as a **real-time software QA team** where every role has **one clear job, strict rules, and a signed handoff** — and zero endless back-and-forth meetings.

> For technical HLD, LLD, APIs, and database schemas, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## 1. The QA Team Roster (Standard Names Used Everywhere)

| Team Role (Management View) | Code / Step ID (Engineering View) | One Job | AI Tier / Engine | Hard Guardrail |
|---|---|---|---|---|
| **QA Delivery Manager** | `manager/workflow.py` (`StateGraph`) | Moves every release through fixed stages, enforces contracts, caps rework at 2 rounds | **Plain Code** *(not AI)* | Cannot improvise or skip gates |
| **Test Author** *(SDET)* | `write_tests` (`test_writer`) | Reads the code change & Team Playbook, writes pytest tests and a short test plan | `strong` LLM *(ReAct)* | Never runs code; never uses Playwright |
| **QA Reviewer** *(Senior QA)* | `review_tests` (`test_reviewer`) | Reviews tests against standards; approves or sends back a concrete fix list | `strong` LLM *(ReAct)* | Blocked by 8 automated checks; max 2 fix rounds |
| **QA Lead Sign-Off** | Human Approval Gate | Optional human green light before tests enter the Test Lab | **Human** | Rejects cleanly without touching Jenkins |
| **Test Lab** *(Build Runner)* | `run_jenkins` (`jenkins/`) | Installs build on clean Windows/web machine, runs tests, reruns failures once | **Jenkins** *(not AI)* | Only role allowed to execute tests |
| **Triage Engineer** *(Defect Triage)* | `analyze_failures` (`failure_analyst`) | Groups failures by root cause, separates install/lab issues from real bugs, flags flaky tests | `strong` LLM *(ReAct)* | Never drops lab (`environment`) or `flaky` flags |
| **Release Reporter** | `write_report` (`report_writer`) | Turns triage findings into a 30-second executive HTML report + JSON drill-down | `cheap` LLM + Jinja2 | Never invents numbers or raw HTML |

Supporting team assets:
- **Team Playbook** (`notes/` + `products/<id>/notes/`) — human-approved rules, layouts, known flaky tests, and past mistakes. The team only reads it.
- **Audit Log** (`runlog/` + SQLite) — records every role's inputs, outputs, rework round, model cost, duration, tags, and PR link.
- **Quality Benchmarks** (`evals/`) — scores any prompt or model upgrade against golden past changes before rollout.

---

## 2. How the Team Works Together (The Orchestration Brain)

```mermaid
flowchart TD
    IN["Code Change Arrives (Git Diff + Product Spec + Team Playbook)"] --> WT

    subgraph MGR["QA Delivery Manager (Deterministic LangGraph StateGraph)"]
        WT["1. Test Author (write_tests — strong LLM)"]
        RT["2. QA Reviewer (review_tests — strong LLM + 8 checks)"]
        LEAD["QA Lead Sign-Off (optional human approval)"]
        LAB["3. Test Lab (run_jenkins — Jenkins only)"]
        TRI["4. Triage Engineer (analyze_failures — strong LLM)"]
        REP["5. Release Reporter (write_report — cheap LLM + Jinja2)"]
        HALT["Stop & Mark Remaining Steps Skipped"]
    end

    WT -->|"Tests + plan + Handoff Card"| RT
    RT -->|"Fix list (round 1 or 2)"| WT
    RT -->|"Still failing after 2 fix rounds"| HALT
    RT -->|"Approved"| LEAD
    LEAD -->|"Rejected"| HALT
    LEAD -->|"Green light"| LAB
    LAB -->|"Build results + rerun once"| TRI
    TRI -->|"Root-cause groups + flaky flags"| REP
    REP --> OUT["Executive HTML Report + Drill-Down JSON"]
```

---

## 3. How Each Specialist Thinks Internally (Bounded ReAct Loop)

Each AI role (`Test Author`, `QA Reviewer`, `Triage Engineer`) can check facts using **read-only tools** (up to 8 steps) before submitting its final structured deliverable:

```mermaid
stateDiagram-v2
    [*] --> ReadAssignment
    ReadAssignment --> CheckFactsLoop: "strategy = auto | react"
    ReadAssignment --> WriteDeliverable: "strategy = single_shot"

    state CheckFactsLoop {
        [*] --> Reason
        Reason --> ReadOnlyTool: "inspect notes, repo, AST, logs, history"
        ReadOnlyTool --> Reason: "observation"
        Reason --> ValidateOutput: "submit final JSON (max 8 steps)"
    }

    ValidateOutput --> Complete: "passes strict Pydantic contract"
    ValidateOutput --> SafeFallback: "error & strategy = auto"
    ValidateOutput --> StopWithError: "error & strategy = react"

    SafeFallback --> WriteDeliverable: "carry findings + enforce JSON schema"
    WriteDeliverable --> Complete: "passes strict Pydantic contract"
    WriteDeliverable --> StopWithError: "invalid JSON / contract error"

    Complete --> [*]
    StopWithError --> [*]
```

---

## 4. Team Handoff Cards (Zero Raw Chat Transcripts)

Instead of passing noisy meeting transcripts from role to role, every handoff is a **short, sourced Handoff Card** (`HandoffNote`):

```mermaid
sequenceDiagram
    participant M as QA Delivery Manager
    participant A as Test Author
    participant R as QA Reviewer
    participant L as Test Lab (Jenkins)
    participant T as Triage Engineer
    participant P as Release Reporter

    M->>A: Change diff + Team Playbook + fix list (if rework)
    A-->>M: Test files + Handoff Card (what, why, open items + sources)
    M->>R: Test files + diff + Playbook + Handoff Card
    R-->>M: Approved or Fix List + Handoff Card

    alt Needs rework (max 2 rounds)
        M->>A: Fix list only (no chat history bloat)
    else Approved (+ optional QA Lead Sign-Off)
        M->>L: Approved tests
        L-->>M: Results + rerun-once flaky check + Handoff Card
        M->>T: Failures + console logs + Playbook + Handoff Card
        T-->>M: Root-cause groups + flaky list + Handoff Card
        M->>P: Triage summary + counts + Handoff Card
        P-->>M: Executive HTML report + JSON drill-down
    end
```

---

## 5. Management Talking Points (Why This Model Works)

| Concern | Unstructured AI Agents | Testmate's QA Team Model |
|---|---|---|
| **Runaway cost / infinite loops** | Agents debate forever | **Capped** — max 2 review rounds & max 8 tool checks per role |
| **Accountability** | Who decided what? | **Full Audit Log** — every step, cost, rework round, and source recorded |
| **Safety** | AI running untrusted code | **Strict separation** — AI writes & reviews; only **Test Lab (Jenkins)** executes |
| **Reliability** | Weak/flaky outputs slip through | **Deterministic gates** — Pydantic contracts + 8-check scorecard + env/flaky rules |
| **Vendor lock-in** | Tied to one provider | **Swappable engine** — move between Ollama, OpenAI, Anthropic, or Gemini via `.env` |
| **Multi-product scale** | Hardcoded per team | **Shared team, pluggable Product Specs** — works across desktop, web, and API products |
