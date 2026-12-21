# JobFlux AI (ai_job_bot) App Layout

- Base URL env var: `APP_BASE_URL` (e.g. staging Next.js URL; never hardcode credentials).
- Web UI routes (use `Selenium` with `WebDriverWait`, never Playwright):
  - `/dashboard`, `/pricing`, `/profile`, `/resume-builder`, `/tools`, `/admin`
- API route changed in commit `17ce97b`:
  - `src/app/api/admin/send-dispatch-report/route.ts` (`/api/admin/send-dispatch-report`)
  - Commit policy: admin failure and 0-job notification emails are suppressed (`console.log` instead of `sendEmail`).
- Open details to confirm in product repo before execution: HTTP auth header env var and test mailbox/log inspection endpoint.
