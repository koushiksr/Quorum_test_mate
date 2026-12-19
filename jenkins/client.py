"""Jenkins REST API client with environment vs test failure classification."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Literal
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from agents.failure_analyst import FailureCase

_ENV_MARKER_RE = re.compile(r"TESTMATE_ENV_FAILURE:\s*(install|launch|agent)", re.IGNORECASE)
_INSTALL_PATTERNS = ("msiexec", "installer failed", "install failed", "setup exited with code")
_LAUNCH_PATTERNS = ("failed to launch", "app crashed on startup", "process exited immediately")
_AGENT_PATTERNS = ("agent went offline", "node is offline", "no executors available")


class JenkinsError(RuntimeError):
    """Raised when Jenkins API configuration or HTTP calls fail."""


class JenkinsConfig(BaseModel):
    """Sanitized Jenkins connection config (never stores the raw API token)."""

    model_config = ConfigDict(extra="forbid")

    base_url: str
    job_name: str
    username: str | None = None
    has_api_token: bool = False
    poll_interval_seconds: float = Field(default=5.0, ge=0.0)
    timeout_seconds: float = Field(default=600.0, gt=0.0)


class JenkinsBuildResult(BaseModel):
    """Normalized Jenkins build outcome separating environment vs test failures."""

    model_config = ConfigDict(extra="forbid")

    build_number: int = Field(ge=1)
    jenkins_url: str | None = None
    result: str
    environment_ok: bool
    environment_stage: Literal["none", "install", "launch", "agent"] = "none"
    environment_error: str | None = None
    total_tests: int = Field(default=0, ge=0)
    failed_tests: int = Field(default=0, ge=0)
    failures: list[FailureCase] = Field(default_factory=list)
    log_excerpt: str = ""


def get_jenkins_config(*, load_env: bool = True) -> JenkinsConfig | None:
    """Load Jenkins settings from environment variables, or None if JENKINS_URL is unset."""
    if load_env:
        load_dotenv()
    base_url = (os.getenv("JENKINS_URL") or "").strip().rstrip("/")
    if not base_url:
        return None
    job_name = (os.getenv("JENKINS_JOB_NAME") or "testmate").strip()
    username = (os.getenv("JENKINS_USER") or "").strip() or None
    token = (os.getenv("JENKINS_API_TOKEN") or "").strip()
    poll_raw = (os.getenv("JENKINS_POLL_INTERVAL_SECONDS") or "5").strip()
    timeout_raw = (os.getenv("JENKINS_TIMEOUT_SECONDS") or "600").strip()
    return JenkinsConfig(
        base_url=base_url,
        job_name=job_name,
        username=username,
        has_api_token=bool(token),
        poll_interval_seconds=float(poll_raw),
        timeout_seconds=float(timeout_raw),
    )


class JenkinsClient:
    """Small httpx-based client for triggering Jenkins builds and fetching results/logs."""

    def __init__(
        self,
        config: JenkinsConfig,
        *,
        api_token: str | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self._api_token = (
            api_token if api_token is not None else (os.getenv("JENKINS_API_TOKEN") or "").strip()
        )
        self._http_client = http_client

    def _job_path(self) -> str:
        parts = [quote(seg, safe="") for seg in self.config.job_name.strip("/").split("/")]
        return f"{self.config.base_url}/job/{'/job/'.join(parts)}"

    def _auth(self) -> tuple[str, str] | None:
        if self.config.username and self._api_token:
            return (self.config.username, self._api_token)
        return None

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            if self._http_client is not None:
                resp = self._http_client.request(method, url, auth=self._auth(), **kwargs)
            else:
                with httpx.Client(timeout=30.0) as client:
                    resp = client.request(method, url, auth=self._auth(), **kwargs)
            return resp
        except httpx.HTTPError as exc:
            raise JenkinsError(f"Jenkins {method} {url} failed: {exc}") from exc

    def trigger_build(self, parameters: dict[str, str]) -> str:
        """Trigger buildWithParameters and return the Jenkins queue item URL."""
        url = f"{self._job_path()}/buildWithParameters"
        resp = self._request("POST", url, params=parameters)
        if resp.status_code not in (200, 201, 202):
            raise JenkinsError(
                f"Jenkins trigger failed with HTTP {resp.status_code}: {resp.text[:300]}"
            )
        location = resp.headers.get("Location") or resp.headers.get("location")
        if not location:
            raise JenkinsError("Jenkins did not return a queue Location header.")
        return location

    def wait_for_build_number(self, queue_url: str) -> int:
        """Poll a Jenkins queue item until it receives a build number."""
        api_url = f"{queue_url.rstrip('/')}/api/json"
        deadline = time.monotonic() + self.config.timeout_seconds
        while time.monotonic() < deadline:
            resp = self._request("GET", api_url)
            if resp.status_code == 200:
                data = resp.json()
                executable = data.get("executable") or {}
                if "number" in executable:
                    return int(executable["number"])
                if data.get("cancelled"):
                    raise JenkinsError(f"Jenkins queue item was cancelled: {queue_url}")
            time.sleep(self.config.poll_interval_seconds)
        raise JenkinsError(f"Timed out waiting for Jenkins build number at {queue_url}")

    def wait_for_completion(self, build_number: int) -> dict[str, Any]:
        """Poll a running Jenkins build until completion and return its JSON metadata."""
        api_url = f"{self._job_path()}/{build_number}/api/json"
        deadline = time.monotonic() + self.config.timeout_seconds
        while time.monotonic() < deadline:
            resp = self._request("GET", api_url)
            if resp.status_code != 200:
                raise JenkinsError(f"Jenkins build poll HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            if not data.get("building", False):
                return data
            time.sleep(self.config.poll_interval_seconds)
        raise JenkinsError(f"Timed out waiting for Jenkins build #{build_number}")

    def fetch_console_log(self, build_number: int) -> str:
        """Download plain-text console output for one build."""
        url = f"{self._job_path()}/{build_number}/consoleText"
        resp = self._request("GET", url)
        if resp.status_code != 200:
            raise JenkinsError(f"Jenkins console log HTTP {resp.status_code}")
        return resp.text

    def fetch_test_report(self, build_number: int) -> dict[str, Any] | None:
        """Download JUnit testReport JSON, or None when no test report was published."""
        url = f"{self._job_path()}/{build_number}/testReport/api/json"
        resp = self._request("GET", url)
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise JenkinsError(f"Jenkins testReport HTTP {resp.status_code}")
        return resp.json()

    def run_and_collect(self, parameters: dict[str, str]) -> JenkinsBuildResult:
        """Trigger a build, wait until done, and return classified test vs environment result."""
        queue_url = self.trigger_build(parameters)
        build_number = self.wait_for_build_number(queue_url)
        build_json = self.wait_for_completion(build_number)
        console_log = self.fetch_console_log(build_number)
        test_report = self.fetch_test_report(build_number)
        return classify_jenkins_result(
            build_number=build_number,
            build_json=build_json,
            test_report=test_report,
            console_log=console_log,
        )


def classify_jenkins_result(
    *,
    build_number: int,
    build_json: dict[str, Any],
    test_report: dict[str, Any] | None,
    console_log: str,
) -> JenkinsBuildResult:
    """Separate environment failures (install/launch/agent) from pytest failures."""
    result_str = str(build_json.get("result") or "UNKNOWN").upper()
    jenkins_url = build_json.get("url")
    log_excerpt = "\n".join(console_log.splitlines()[-60:])

    env_stage, env_error = _detect_environment_failure(console_log, test_report, result_str)
    if env_stage != "none":
        return JenkinsBuildResult(
            build_number=build_number,
            jenkins_url=jenkins_url,
            result=result_str,
            environment_ok=False,
            environment_stage=env_stage,
            environment_error=env_error,
            total_tests=0,
            failed_tests=0,
            failures=[],
            log_excerpt=log_excerpt,
        )

    total_tests = 0
    failures: list[FailureCase] = []
    if test_report:
        total_tests = int(test_report.get("passCount") or 0) + int(
            test_report.get("failCount") or 0
        ) + int(test_report.get("skipCount") or 0)
        for suite in test_report.get("suites") or []:
            for case in suite.get("cases") or []:
                status = str(case.get("status") or "").upper()
                if status in {"FAILED", "REGRESSION"}:
                    cls = case.get("className") or ""
                    name = case.get("name") or "unknown_test"
                    test_id = f"{cls}::{name}" if cls else name
                    failures.append(
                        FailureCase(
                            test_id=test_id,
                            error_message=str(case.get("errorDetails") or "Test failed"),
                            traceback=str(case.get("errorStackTrace") or "")[:1500],
                            rerun_status="not_run",
                        )
                    )

    return JenkinsBuildResult(
        build_number=build_number,
        jenkins_url=jenkins_url,
        result=result_str,
        environment_ok=True,
        environment_stage="none",
        environment_error=None,
        total_tests=total_tests,
        failed_tests=len(failures),
        failures=failures,
        log_excerpt=log_excerpt,
    )


def _detect_environment_failure(
    console_log: str,
    test_report: dict[str, Any] | None,
    result_str: str,
) -> tuple[Literal["none", "install", "launch", "agent"], str | None]:
    marker = _ENV_MARKER_RE.search(console_log)
    if marker:
        stage = marker.group(1).lower()
        return stage, f"Environment failure during '{stage}' stage (see Jenkins console log)."  # type: ignore[return-value]

    lower = console_log.lower()
    if test_report is None and result_str not in {"SUCCESS", "UNSTABLE"}:
        if any(pat in lower for pat in _INSTALL_PATTERNS):
            return "install", "Build installer failed before pytest could run."
        if any(pat in lower for pat in _LAUNCH_PATTERNS):
            return "launch", "Product build failed to launch before pytest could run."
        if any(pat in lower for pat in _AGENT_PATTERNS):
            return "agent", "Windows Jenkins agent became unavailable."
    return "none", None
