# Dell Windows Client — Product Playbook Template

Copy this folder to `products/<your_product_id>/` and replace placeholders with verified, non-secret product facts.

## Application Under Test
- Installer env var: `APP_MSI_PATH` (or EXE path via `APP_EXE_PATH`)
- Clean agent baseline: Windows 11 clean snapshot with admin elevation only when required by the installer
- Launch check: verify process starts and main window responds within `LAUNCH_TIMEOUT_SECONDS` (default 30s)

## Automation Conventions (Mandatory)
- Framework: `pytest` + `pywinauto` (`backend="uia"`)
- Never invent `AutomationId` values — read actual IDs from the repo or Inspect.exe, otherwise list them under `handoff.what_is_still_open`
- Never hardcode credentials, tokens, or service tags inside generated tests

## Known Environment Failure Signatures
- `msiexec` non-zero exit code (`1603`, `1618`) -> classify as `environment` (`install`), do not file product bugs
- Process crashes before main window appears -> classify as `environment` (`launch`)
- Offline agent / missing Win11 snapshot -> classify as `environment` (`agent`)
