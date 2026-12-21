# Windows Desktop App Layout (Sample)

- Primary UI automation stack: `pywinauto` with `backend="uia"`.
- Target executable path is provided via `APP_EXE_PATH` (never hardcode install paths).
- Use `wait("ready", timeout=15)` or `wait_until_passes(...)`; never use `time.sleep(...)`.
- Document real window titles and `auto_id` values here before running against production builds.
