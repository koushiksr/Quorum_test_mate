"""Auto-fetch latest git diff, commit metadata, and framework/stack from a repo URL or path."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from manager.products import ProductProfile

ProductType = Literal["desktop", "web", "api", "hybrid"]
FetchSource = Literal["github_api", "local_git", "product_profile", "manual"]

_GITHUB_URL_RE = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
_DIFF_FILE_RE = re.compile(r"^diff --git a/.+? b/(.+)$", re.MULTILINE)
_MAX_DIFF_CHARS = 24_000


class RepoContext(BaseModel):
    """Auto-discovered repository metadata, detected framework, and latest diff."""

    model_config = ConfigDict(extra="forbid")

    repo_ref: str = "HEAD"
    source: FetchSource = "product_profile"
    latest_commit_sha: str = ""
    latest_commit_message: str = ""
    latest_commit_author: str = ""
    changed_files: list[str] = Field(default_factory=list)
    diff_text: str = ""
    detected_frameworks: list[str] = Field(default_factory=list)
    detected_product_type: ProductType = "hybrid"
    recommended_test_stack: list[str] = Field(default_factory=lambda: ["pytest"])
    existing_test_frameworks: list[str] = Field(default_factory=list)
    root_entries: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def parse_github_slug(repo_url: str) -> tuple[str, str] | None:
    """Return (owner, repo) for a GitHub HTTPS/SSH URL or owner/repo shorthand."""
    raw = repo_url.strip()
    if not raw or raw.startswith(("/", ".", "~")):
        return None
    if "://" in raw and "github.com" not in raw.lower():
        return None
    match = _GITHUB_URL_RE.match(raw)
    if not match:
        return None
    return match.group(1), match.group(2)


def detect_frameworks_from_files(
    root_entries: list[str],
    *,
    package_json: dict[str, Any] | None = None,
    pyproject_text: str = "",
    requirements_text: str = "",
    has_api_routes: bool = False,
) -> tuple[list[str], ProductType, list[str], list[str], list[str]]:
    """Detect app frameworks, product type, recommended Testmate stack, existing tests, warnings."""
    names = {e.lower() for e in root_entries}
    frameworks: list[str] = []
    existing_tests: list[str] = []
    warnings: list[str] = []

    deps: dict[str, Any] = {}
    if isinstance(package_json, dict):
        for section in ("dependencies", "devDependencies"):
            block = package_json.get(section)
            if isinstance(block, dict):
                deps.update(block)
    dep_names = {k.lower() for k in deps}

    is_web = False
    is_api = has_api_routes
    is_desktop = False

    if any(n.startswith("next.config") for n in names) or "next" in dep_names:
        frameworks.append("Next.js")
        is_web = True
        is_api = True  # Next.js apps routinely expose /api routes or app/api handlers.
    elif "react" in dep_names:
        frameworks.append("React")
        is_web = True
    elif "vue" in dep_names or "nuxt" in dep_names:
        frameworks.append("Nuxt" if "nuxt" in dep_names else "Vue")
        is_web = True
    elif "@angular/core" in dep_names or "angular.json" in names:
        frameworks.append("Angular")
        is_web = True

    if any(n.startswith("capacitor.config") for n in names) or "@capacitor/core" in dep_names:
        frameworks.append("Capacitor")
    if "electron" in dep_names:
        frameworks.append("Electron")
        is_desktop = True
    if "tsconfig.json" in names or "typescript" in dep_names:
        frameworks.append("TypeScript")
    if "package.json" in names and not frameworks:
        frameworks.append("Node.js")
        is_api = True

    if any(n.endswith((".sln", ".csproj", ".wixproj", ".msi")) for n in names):
        frameworks.append("Windows Desktop (.NET)")
        is_desktop = True
    if "pom.xml" in names or "build.gradle" in names or "build.gradle.kts" in names:
        frameworks.append("Java / JVM")
        is_api = True
    if "go.mod" in names:
        frameworks.append("Go")
        is_api = True
    if "cargo.toml" in names:
        frameworks.append("Rust")

    py_blob = f"{pyproject_text}\n{requirements_text}".lower()
    if py_blob.strip() or "pyproject.toml" in names or "requirements.txt" in names:
        frameworks.append("Python")
        if "fastapi" in py_blob:
            frameworks.append("FastAPI")
            is_api = True
        if "django" in py_blob:
            frameworks.append("Django")
            is_web = True
            is_api = True
        if "flask" in py_blob:
            frameworks.append("Flask")
            is_web = True
            is_api = True
        if "pywinauto" in py_blob:
            is_desktop = True

    for candidate in ("jest", "vitest", "cypress", "mocha"):
        if candidate in dep_names or any(n.startswith(f"{candidate}.config") for n in names):
            existing_tests.append(candidate)
    if "playwright" in dep_names or "@playwright/test" in dep_names or any(
        n.startswith("playwright.config") for n in names
    ):
        existing_tests.append("playwright")
        warnings.append(
            "Playwright detected in repo; Testmate generates pytest + Selenium tests instead."
        )
    if "pytest" in py_blob or "pytest.ini" in names or "conftest.py" in names:
        existing_tests.append("pytest")

    if is_desktop and not is_web and not is_api:
        product_type: ProductType = "desktop"
        stack = ["pytest", "pywinauto"]
    elif is_web and is_api:
        product_type = "hybrid"
        stack = ["pytest", "selenium", "requests"]
    elif is_web:
        product_type = "web"
        stack = ["pytest", "selenium"]
    elif is_api and not is_desktop:
        product_type = "api"
        stack = ["pytest", "requests"]
    else:
        product_type = "hybrid"
        stack = ["pytest", "pywinauto", "selenium", "requests"]

    if is_desktop and (is_web or is_api):
        product_type = "hybrid"
        stack = ["pytest", "pywinauto", "selenium", "requests"]

    if not frameworks:
        frameworks = ["Unknown / Custom"]
    return frameworks, product_type, stack, existing_tests, warnings


def fetch_repo_context(
    *,
    product: ProductProfile | None = None,
    repo_url: str | None = None,
    repo_dir: str | Path | None = None,
    http_client: httpx.Client | None = None,
    timeout_seconds: float = 12.0,
) -> RepoContext:
    """Auto-fetch latest commit, diff, and framework stack from a local checkout or GitHub URL."""
    if repo_dir:
        candidate = Path(repo_dir).expanduser()
        if candidate.is_dir():
            return _inspect_local_repo(candidate, product=product)

    raw_url = (repo_url or (product.repo_url if product else "") or "").strip()
    if raw_url:
        local_candidate = Path(raw_url).expanduser()
        if local_candidate.is_dir():
            return _inspect_local_repo(local_candidate, product=product)
        slug = parse_github_slug(raw_url)
        if slug is not None:
            return _inspect_github_repo(
                slug[0],
                slug[1],
                http_client=http_client,
                timeout_seconds=timeout_seconds,
            )
        return _from_profile(
            product,
            repo_ref=raw_url,
            warning=f"Auto-fetch supports GitHub URLs or local git folders (got '{raw_url}').",
        )

    return _from_profile(
        product,
        warning="No repo URL configured for this product yet. Connect a repo to auto-fetch diffs.",
    )


def enrich_product_from_context(product: ProductProfile, context: RepoContext) -> ProductProfile:
    """Merge auto-detected type, stack, and repo_ref into a ProductProfile copy."""
    updates: dict[str, Any] = {}
    if context.source in ("github_api", "local_git"):
        updates["product_type"] = context.detected_product_type
        updates["test_stack"] = context.recommended_test_stack
        if context.repo_ref:
            updates["repo_ref"] = context.repo_ref
        if context.detected_frameworks:
            fw = ", ".join(context.detected_frameworks)
            updates["description"] = f"{product.description} [Detected: {fw}]".strip()
    return product.model_copy(update=updates)


def _inspect_local_repo(repo_path: Path, *, product: ProductProfile | None) -> RepoContext:
    entries = sorted(p.name for p in repo_path.iterdir() if not p.name.startswith(".git"))
    pkg = _read_json_safe(repo_path / "package.json")
    pyproject = _read_text_safe(repo_path / "pyproject.toml")
    reqs = _read_text_safe(repo_path / "requirements.txt")
    has_api = (repo_path / "src" / "app" / "api").is_dir() or (repo_path / "pages" / "api").is_dir()

    frameworks, ptype, stack, existing, warnings = detect_frameworks_from_files(
        entries,
        package_json=pkg,
        pyproject_text=pyproject,
        requirements_text=reqs,
        has_api_routes=has_api,
    )

    sha = author = message = diff_text = ""
    changed: list[str] = []
    if (repo_path / ".git").exists():
        log_out = _run_git(repo_path, ["log", "-1", "--format=%H%n%an%n%s"])
        lines = log_out.splitlines()
        if len(lines) >= 3:
            sha, author, message = lines[0], lines[1], lines[2]
        diff_text = _run_git(repo_path, ["diff", "HEAD~1..HEAD"])
        if not diff_text.strip():
            diff_text = _run_git(repo_path, ["show", "--format=", "HEAD"])
        changed = _extract_changed_files(diff_text)
    else:
        warnings.append("Folder is not a git repository; framework detected without git diff.")

    short = sha[:7] if sha else "HEAD"
    label = product.product_id if product else repo_path.name
    return RepoContext(
        repo_ref=f"{label}@{short}",
        source="local_git",
        latest_commit_sha=sha,
        latest_commit_message=message,
        latest_commit_author=author,
        changed_files=changed,
        diff_text=diff_text[:_MAX_DIFF_CHARS],
        detected_frameworks=frameworks,
        detected_product_type=ptype,
        recommended_test_stack=stack,
        existing_test_frameworks=existing,
        root_entries=entries[:40],
        warnings=warnings,
    )


def _inspect_github_repo(
    owner: str,
    repo: str,
    *,
    http_client: httpx.Client | None,
    timeout_seconds: float,
) -> RepoContext:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "testmate-enterprise",
    }
    token = (os.getenv("GITHUB_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    warnings: list[str] = []
    sha = author = message = diff_text = ""
    entries: list[str] = []
    pkg: dict[str, Any] | None = None
    pyproject = ""
    reqs = ""

    def _get(url: str, accept: str | None = None) -> httpx.Response:
        req_headers = dict(headers)
        if accept:
            req_headers["Accept"] = accept
        if http_client is not None:
            return http_client.get(url, headers=req_headers, timeout=timeout_seconds)
        with httpx.Client(timeout=timeout_seconds) as client:
            return client.get(url, headers=req_headers)

    base = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        commits_resp = _get(f"{base}/commits?per_page=1")
        commits_resp.raise_for_status()
        commits = commits_resp.json()
        if isinstance(commits, list) and commits:
            head = commits[0]
            sha = str(head.get("sha") or "")
            commit_obj = head.get("commit") or {}
            author = str((commit_obj.get("author") or {}).get("name") or "")
            message = str(commit_obj.get("message") or "").splitlines()[0]

        if sha:
            diff_resp = _get(f"{base}/commits/{sha}", accept="application/vnd.github.v3.diff")
            if diff_resp.status_code == 200:
                diff_text = diff_resp.text[:_MAX_DIFF_CHARS]
            else:
                warnings.append(
                    f"Could not fetch diff for {sha[:7]} (HTTP {diff_resp.status_code})."
                )

        contents_resp = _get(f"{base}/contents")
        if contents_resp.status_code == 200:
            contents = contents_resp.json()
            if isinstance(contents, list):
                entries = sorted(str(item.get("name")) for item in contents if item.get("name"))

        lower_set = {e.lower() for e in entries}
        if "package.json" in lower_set:
            raw = _fetch_github_text(_get, f"{base}/contents/package.json")
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        pkg = parsed
                except json.JSONDecodeError:
                    pass
        if "pyproject.toml" in lower_set:
            pyproject = _fetch_github_text(_get, f"{base}/contents/pyproject.toml") or ""
        if "requirements.txt" in lower_set:
            reqs = _fetch_github_text(_get, f"{base}/contents/requirements.txt") or ""
    except httpx.HTTPError as exc:
        warnings.append(f"GitHub fetch failed for {owner}/{repo}: {exc}")

    changed = _extract_changed_files(diff_text)
    has_api = any("/api/" in p or p.startswith("api/") for p in changed)
    frameworks, ptype, stack, existing, fw_warnings = detect_frameworks_from_files(
        entries,
        package_json=pkg,
        pyproject_text=pyproject,
        requirements_text=reqs,
        has_api_routes=has_api,
    )
    warnings.extend(fw_warnings)
    short = sha[:7] if sha else "HEAD"
    return RepoContext(
        repo_ref=f"{owner}/{repo}@{short}",
        source="github_api",
        latest_commit_sha=sha,
        latest_commit_message=message,
        latest_commit_author=author,
        changed_files=changed,
        diff_text=diff_text,
        detected_frameworks=frameworks,
        detected_product_type=ptype,
        recommended_test_stack=stack,
        existing_test_frameworks=existing,
        root_entries=entries[:40],
        warnings=warnings,
    )


def _fetch_github_text(getter: Any, url: str) -> str | None:
    resp = getter(url)
    if resp.status_code != 200:
        return None
    data = resp.json()
    if isinstance(data, dict) and data.get("encoding") == "base64" and data.get("content"):
        raw = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        return raw[:32_000]
    return None


def _from_profile(
    product: ProductProfile | None,
    *,
    repo_ref: str | None = None,
    warning: str = "",
) -> RepoContext:
    if product is None:
        return RepoContext(
            repo_ref=repo_ref or "HEAD",
            source="product_profile",
            warnings=[warning] if warning else [],
        )
    return RepoContext(
        repo_ref=repo_ref or product.repo_ref,
        source="product_profile",
        detected_frameworks=[product.product_type.title()],
        detected_product_type=product.product_type,
        recommended_test_stack=list(product.test_stack),
        warnings=[warning] if warning else [],
    )


def _run_git(repo_path: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _extract_changed_files(diff_text: str) -> list[str]:
    return list(dict.fromkeys(_DIFF_FILE_RE.findall(diff_text)))[:30]


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _read_text_safe(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:32_000]
    except OSError:
        return ""
