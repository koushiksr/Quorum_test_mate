# Test Conventions

- **Runner:** Use `pytest` for all generated tests.
- **Windows desktop app:** Use `pywinauto` (`backend="uia"`) with explicit window/control waits.
- **Web apps:** Use `Selenium` (`WebDriverWait` + expected conditions). **Do not use Playwright.**
- **Naming:** File names follow `test_<area>.py`; test functions follow `test_<behavior_under_test>`.
- **Assertions:** Keep assertions specific and deterministic; include a short failure message when checking business rules.
- **Configuration:** Read target URLs, app paths, and credentials from environment variables (`os.getenv`), never hardcode secrets.
- **Isolation:** Each test should clean up any state it creates and avoid depending on execution order.
