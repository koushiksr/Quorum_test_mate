# Past Mistakes

*(Human-approved entries only. Keep short so prompts stay focused.)*

- Never import or reference Playwright; use Selenium for web UI tests.
- Avoid fixed `time.sleep(...)` calls; prefer `WebDriverWait` (Selenium) and `wait(...)` / `wait_until_passes(...)` (pywinauto).
- Do not invent UI selectors, AutomationIds, or API fields that are absent from the diff or `notes/app_layout.md` — list missing details in `handoff.what_is_still_open`.
- Never embed test execution commands or subprocess calls to run pytest inside generated test modules; Jenkins executes tests.
