# Testmate — Agent Orchestration Flow ("The Brain")

A focused view of **only** the multi-agent orchestration layer — no UI, database, or infrastructure details.

> For full system HLD, LLD, APIs, and schemas, see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## 1. The Two-Level Brain

Testmate intentionally splits intelligence into **two bounded layers**:

1. **Outer Brain (Plain-Code Manager — LangGraph `StateGraph`):** Deterministic sequence, strict Pydantic contracts, sourced handoffs, hard review gates, and a maximum of **2 fix loops**. Agents never chat freely with each other.
2. **Inner Brain (Bounded Read-Only ReAct Loop inside each specialist):** Individual specialists (`test_writer`, `test_reviewer`, `failure_analyst`) may call scoped **read-only** tools (max 8 graph steps) to inspect notes, files, AST syntax, policy, logs, and history before returning one strict JSON object.

---

## 2. Core Agent Flow

```mermaid
flowchart TD
    IN["Inputs: Git Diff + Product Profile + Markdown Notes"] --> WT

    subgraph OUTER["Deterministic LangGraph StateGraph (Plain Code Orchestrator)"]
        WT["1. Test Writer Agent (strong LLM, ReAct)"]
        RT["2. Test Reviewer Agent (strong LLM, ReAct + 8-check gate)"]
        GATE["Human Approval Gate (optional)"]
        EXEC["3. Execution Boundary (Jenkins only — never an agent)"]
        FA["4. Failure Analyst Agent (strong LLM, ReAct + hard gates)"]
        RW["5. Report Writer Agent (cheap LLM, single-shot summary + Jinja2)"]
        STOP["Halt & Mark Downstream Skipped"]
    end

    WT -->|"TestWriterAgentOutput + HandoffNote"| RT
    RT -->|"Rejected & loop < 2 (structured fix_list)"| WT
    RT -->|"Rejected after 2 fix loops OR schema error"| STOP
    RT -->|"Approved"| GATE
    GATE -->|"Rejected"| STOP
    GATE -->|"Approved"| EXEC
    EXEC -->|"JenkinsRunOutput (env vs test + rerun once)"| FA
    FA -->|"FailureAnalystAgentOutput (root causes + flaky list)"| RW
    RW --> OUT["Outputs: HTML QA Report + JSON Drill-Down"]
```

---

## 3. Inside One Specialist (Inner ReAct Loop + Safe Fallback)

```mermaid
stateDiagram-v2
    [*] --> ReceiveContract
    ReceiveContract --> ReadOnlyReAct: "strategy = auto | react"
    ReceiveContract --> StructuredJSON: "strategy = single_shot"

    state ReadOnlyReAct {
        [*] --> Think
        Think --> CallTool: "emit tool_call"
        CallTool --> Think: "return read-only observation"
        Think --> Validate: "final JSON (max 8 steps)"
    }

    Validate --> EmitOutput: "passes Pydantic schema"
    Validate --> AutoFallback: "error & strategy = auto"
    Validate --> FailStep: "error & strategy = react"

    AutoFallback --> StructuredJSON: "pass tool findings + strict json_schema"
    StructuredJSON --> EmitOutput: "passes Pydantic schema"
    StructuredJSON --> FailStep: "invalid JSON / schema violation"

    EmitOutput --> [*]
    FailStep --> [*]
```

---

## 4. What Each Agent Sees, Uses, and Owns

| Agent | Role (One Job Only) | Model Tier | Read-Only Tools | Cannot Do |
|---|---|---|---|---|
| **Test Writer** | Read diff + product notes → write pytest modules & plan | `strong` | `read_product_notes`, `read_repo_file`, `search_repo`, `validate_pytest_syntax`, `check_test_policy` | Cannot run pytest, shell commands, or use Playwright |
| **Test Reviewer** | Approve tests or return concrete blocker/warning fix list | `strong` | `read_product_notes`, `read_repo_file`, `run_writer_scorecard` | Cannot edit files or bypass the 8-check deterministic gate |
| **Failure Analyst** | Group Jenkins failures by root cause & flag flaky/env issues | `strong` | `read_product_notes`, `query_past_runs`, `search_jenkins_log` | Cannot rerun tests or drop `environment` / `flaky` groups |
| **Report Writer** | Turn analyst groups into a concise QA summary + actions | `cheap` | *(none — single-shot JSON)* | Cannot invent failures or inject raw HTML (Jinja2 autoescapes) |

---

## 5. Structured Handoffs (No Chat Transcripts)

Every hop between nodes passes a compact, validated **`HandoffNote`** instead of conversation history:

```mermaid
sequenceDiagram
    participant Manager as LangGraph Manager
    participant Writer as Test Writer
    participant Reviewer as Test Reviewer
    participant Jenkins as Jenkins Runner
    participant Analyst as Failure Analyst
    participant Reporter as Report Writer

    Manager->>Writer: diff + notes + fix_list (if retry)
    Writer-->>Manager: files + plan + HandoffNote(from_step="write_tests")
    Manager->>Reviewer: files + diff + notes + previous HandoffNote
    Reviewer-->>Manager: approved/fix_list + HandoffNote(from_step="review_tests")

    alt rejected and loops < 2
        Manager->>Writer: loop back with fix_list only (no raw transcript)
    else approved
        Manager->>Jenkins: approved test files
        Jenkins-->>Manager: build results + rerun outcomes + HandoffNote
        Manager->>Analyst: failures + log excerpt + notes + HandoffNote
        Analyst-->>Manager: failure_groups + flaky_tests + HandoffNote
        Manager->>Reporter: groups + counts + HandoffNote
        Reporter-->>Manager: report_summary + recommended_actions + HandoffNote
    end
```

Every `HandoffNote` carries only three fields, each tied to a concrete source:
- `what_was_done`: `[{text, source}]`
- `why`: `[{text, source}]`
- `what_is_still_open`: `[{text, source}]`

---

## 6. Why This Beats Free-Form Multi-Agent Chat

| Property | Free-Form Agent Chat | Testmate's Two-Level Brain |
|---|---|---|
| Infinite loops | Possible | **Impossible** — hard cap of 2 fix loops & 8 ReAct steps |
| Silent hallucinations | Common | **Blocked** — strict Pydantic contracts + deterministic gates |
| Agents running unsafe code | Risky | **Blocked** — zero shell/exec tools; only Jenkins runs tests |
| Token cost & auditability | Bloats with transcripts | **Bounded** — compact sourced `HandoffNote` per step |
| Model switching | Fragile prompts | **Swappable** — external `prompts/<agent>/v*.md` + `LLMClient` |
