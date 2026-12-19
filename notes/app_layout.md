# App Layout

*(Update this note to reflect your product builds, window titles, and web routes.)*

- **Primary product:** Windows desktop application tested via `pywinauto`.
  - Keep window titles and AutomationIds documented here once confirmed.
- **Web apps:** Browser-based frontends and admin portals tested via `Selenium`.
  - Document base URL env vars (e.g., `APP_BASE_URL`) and key routes here.
- **API routes:** HTTP endpoints can be exercised with `pytest` + `requests`/`httpx` when UI interaction is not needed.
