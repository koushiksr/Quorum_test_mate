---
name: testmate-qa
description: Onboard Dell/enterprise products into Testmate, manage versioned prompts, run Quality Benchmarks, and query read-only context via testmate-mcp.
---

# Testmate QA Team Skill

Use this skill when onboarding a new product (desktop, web, API, or hybrid), tuning specialist prompts, reviewing benchmark scores, or querying Testmate context through `testmate-mcp`.

## 1. Onboard a New Product (5 Minutes, Zero Code Changes)
1. Copy `products/dell_windows_template/` (for Windows desktop clients) or `products/ai_job_bot/` (for web/hybrid apps) to `products/<product_id>/`.
2. Update `profile.yaml`:
   - `product_id`, `display_name`, `product_type` (`desktop` | `web` | `api` | `hybrid`)
   - `test_stack`: strictly `pytest`, `pywinauto`, `selenium`, `requests` (never Playwright)
   - `tests_repo_url`: point to the matching independent test repo (`web-selenium`, `windows-desktop`, or `api`)
   - `require_human_approval`: set `true` for desktop/firmware clients requiring QA Lead Sign-Off
3. Add verified, non-secret layout and known flaky notes under `products/<product_id>/notes/*.md`.
4. Verify auto-detection without touching any product repo:
   ```bash
   uv run testmate-ui --port 8000 --allow-unsigned
   ```

## 2. Evolve Prompts Safely (Measured via Quality Benchmarks)
1. Copy `prompts/<agent>/v1.md` to `prompts/<agent>/v2.md` and update `version: v2` in frontmatter.
2. Run the deterministic harness first:
   ```bash
   uv run testmate-evals --mode mock --min-score 1.0
   ```
3. Compare `v1` vs `v2` on your configured LLM before changing defaults:
   ```bash
   uv run testmate-evals --mode live --prompt-version v1 --json
   uv run testmate-evals --mode live --prompt-version v2 --json
   ```

## 3. Connect Read-Only Enterprise Context (Dell Network)
Configure optional read-only environment variables in `.env` (never commit secrets):
- `DELL_JIRA_URL`, `DELL_ADO_URL`, `DELL_CONFLUENCE_URL`, `DELL_ARTIFACTORY_URL`, `DELL_ENTERPRISE_TOKEN`
- `GITHUB_TOKEN` (for private repo diff auto-fetch and PR opening)

## 4. Query Testmate via MCP (`testmate-mcp`)
Register stdio command `uv run testmate-mcp` in your MCP client. All exposed tools are strictly read-only:
- `testmate_list_products`
- `testmate_inspect_repo`
- `testmate_retrieve_context`
- `testmate_list_runs`
- `testmate_enterprise_readiness`
- `testmate_run_benchmarks`

## Hard Rules
- Never push generated tests directly into product source repos; open PRs against the independent test repos.
- Never disable deterministic gates (`no_playwright`, `no_unfilled_placeholders`, `no_hardcoded_secrets`, `env`/`flaky` analysis rules).
- Never commit `.env` or raw tokens.
