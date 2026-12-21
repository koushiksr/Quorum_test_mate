"""Independent per-stack test repository routing, run tagging, and PR publishing."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from manager.products import ProductProfile

_DEFAULT_DESKTOP_REPO = "https://github.com/koushiksr/testmate-tests-windows-desktop"
_DEFAULT_WEB_REPO = "https://github.com/koushiksr/testmate-tests-web-selenium"
_DEFAULT_API_REPO = "https://github.com/koushiksr/testmate-tests-api"

_UNSAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_UNSAFE_FILE_CHARS = set('<>:"|?*\\/')
_GITHUB_SLUG_RE = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)

CommandRunner = Callable[[list[str], Path | None], subprocess.CompletedProcess[str]]


class PublishResult(BaseModel):
    """Outcome of committing approved tests onto a dedicated test-repo PR branch."""

    model_config = ConfigDict(extra="forbid")

    tests_repo: str
    tests_repo_url: str
    branch_name: str
    commit_sha: str
    files_copied: list[str] = Field(default_factory=list)
    pr_url: str = ""
    status: str = "pushed"


def sanitize_slug(value: str, *, fallback: str = "default") -> str:
    """Return a filesystem- and git-branch-safe identifier."""
    cleaned = _UNSAFE_SLUG_RE.sub("-", value.strip()).strip("-.")
    return cleaned.lower() or fallback


def repo_short_name(repo_url: str) -> str:
    """Extract owner/repo from a GitHub URL when possible."""
    match = _GITHUB_SLUG_RE.match(repo_url.strip())
    if match:
        return match.group(1)
    return repo_url.rstrip("/").split("/")[-1].removesuffix(".git")


def resolve_tests_repo(
    product: ProductProfile | None,
    test_stack: list[str] | None = None,
) -> tuple[str, str]:
    """Map a product and detected test stack to its independent destination test repo."""
    if product is not None and product.tests_repo_url.strip():
        url = product.tests_repo_url.strip().rstrip("/")
        return url, repo_short_name(url)

    stack_lower = {s.lower() for s in (test_stack or (product.test_stack if product else []))}
    ptype = product.product_type if product is not None else "hybrid"

    if "pywinauto" in stack_lower or ptype == "desktop":
        url = (os.getenv("TESTMATE_REPO_DESKTOP_URL") or _DEFAULT_DESKTOP_REPO).strip()
    elif "selenium" in stack_lower or ptype in ("web", "hybrid"):
        url = (os.getenv("TESTMATE_REPO_WEB_URL") or _DEFAULT_WEB_REPO).strip()
    else:
        url = (os.getenv("TESTMATE_REPO_API_URL") or _DEFAULT_API_REPO).strip()

    url = url.rstrip("/")
    return url, repo_short_name(url)


def build_run_tags(
    product: ProductProfile | None,
    test_stack: list[str] | None = None,
) -> list[str]:
    """Build categorized product + test-stack tags persisted with every run."""
    tags: list[str] = []
    if product is not None and product.product_id.strip():
        tags.append(f"product:{sanitize_slug(product.product_id)}")
    raw_stack = test_stack if test_stack is not None else (product.test_stack if product else [])
    for item in raw_stack:
        cleaned = sanitize_slug(item, fallback="")
        if cleaned:
            tag = f"stack:{cleaned}"
            if tag not in tags:
                tags.append(tag)
    return tags


def publish_tests_to_pr(
    *,
    product_id: str,
    run_id: str,
    source_files: list[str],
    tests_repo_url: str,
    repo_ref: str = "HEAD",
    tags: list[str] | None = None,
    cache_dir: str | Path = ".testmate/test_repos",
    create_pr: bool = True,
    runner: CommandRunner | None = None,
) -> PublishResult:
    """Copy approved .py files into an independent test repo branch and open a PR."""
    valid_sources = _validate_source_files(source_files)
    if not valid_sources:
        raise ValueError("No valid generated .py files available to publish.")

    exec_cmd = runner or _default_runner
    product_slug = sanitize_slug(product_id, fallback="app")
    run_slug = sanitize_slug(run_id)
    branch_name = f"testmate/{product_slug}/{run_slug}"
    if branch_name in ("main", "master"):
        raise ValueError("Refusing to push directly to main/master.")

    short = repo_short_name(tests_repo_url)
    repo_dir = Path(cache_dir) / sanitize_slug(short.replace("/", "_"), fallback="tests-repo")
    repo_dir.parent.mkdir(parents=True, exist_ok=True)

    if not (repo_dir / ".git").is_dir():
        _must_run(exec_cmd, ["git", "clone", "--depth", "1", tests_repo_url, str(repo_dir)], None)
    else:
        _must_run(exec_cmd, ["git", "fetch", "--depth", "1", "origin", "main"], repo_dir)
        _must_run(exec_cmd, ["git", "checkout", "-B", "main", "origin/main"], repo_dir)

    _must_run(exec_cmd, ["git", "checkout", "-B", branch_name], repo_dir)

    dest_dir = repo_dir / "tests" / product_slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for src in valid_sources:
        dest = dest_dir / _safe_filename(src.name)
        shutil.copy2(src, dest)
        copied.append(dest.relative_to(repo_dir).as_posix())

    meta_path = dest_dir / "TESTMATE_META.json"
    meta_path.write_text(
        json.dumps(
            {
                "product_id": product_id,
                "run_id": run_id,
                "source_repo_ref": repo_ref,
                "tags": tags or [],
                "files": copied,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    copied.append(meta_path.relative_to(repo_dir).as_posix())

    _must_run(exec_cmd, ["git", "add", "--", *copied], repo_dir)
    _must_run(
        exec_cmd,
        [
            "git",
            "-c",
            "user.name=Testmate Bot",
            "-c",
            "user.email=testmate@localhost",
            "commit",
            "-m",
            f"testmate({product_slug}): add approved tests for {run_id}",
        ],
        repo_dir,
    )
    sha_proc = _must_run(exec_cmd, ["git", "rev-parse", "HEAD"], repo_dir)
    commit_sha = sha_proc.stdout.strip()

    _must_run(exec_cmd, ["git", "push", "-u", "origin", branch_name], repo_dir)

    pr_url = ""
    status = "pushed"
    if create_pr and "/" in short:
        title = f"[Testmate] {product_slug}: tests for {repo_ref} ({run_slug})"
        body = (
            f"Automated tests generated by **Testmate** and kept decoupled from the app repo.\n\n"
            f"- **Product:** `{product_id}`\n"
            f"- **Run ID:** `{run_id}`\n"
            f"- **Source Ref:** `{repo_ref}`\n"
            f"- **Tags:** {', '.join(f'`{t}`' for t in (tags or [])) or 'none'}\n"
            f"- **Files:** {len(valid_sources)} pytest module(s)\n"
        )
        pr_proc = exec_cmd(
            [
                "gh",
                "pr",
                "create",
                "--repo",
                short,
                "--head",
                branch_name,
                "--base",
                "main",
                "--title",
                title,
                "--body",
                body,
            ],
            repo_dir,
        )
        if pr_proc.returncode == 0:
            pr_url = pr_proc.stdout.strip().splitlines()[-1] if pr_proc.stdout.strip() else ""
            status = "pr_opened"
        else:
            status = "pushed_no_pr"

    return PublishResult(
        tests_repo=short,
        tests_repo_url=tests_repo_url,
        branch_name=branch_name,
        commit_sha=commit_sha,
        files_copied=copied,
        pr_url=pr_url,
        status=status,
    )


def _validate_source_files(paths: list[str]) -> list[Path]:
    result: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.suffix != ".py" or not path.is_file():
            continue
        if any(ch in path.name for ch in _UNSAFE_FILE_CHARS):
            raise ValueError(f"Unsafe generated filename '{path.name}' cannot be published.")
        result.append(path)
    return result


def _safe_filename(name: str) -> str:
    if name.startswith(".") or ".." in name or any(ch in name for ch in _UNSAFE_FILE_CHARS):
        raise ValueError(f"Unsafe generated filename '{name}'.")
    return name


def _default_runner(cmd: list[str], cwd: Path | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)


def _must_run(
    runner: CommandRunner,
    cmd: list[str],
    cwd: Path | None,
) -> subprocess.CompletedProcess[str]:
    proc = runner(cmd, cwd)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()[:300]
        raise RuntimeError(f"Command failed ({' '.join(cmd[:3])}): {err}")
    return proc
