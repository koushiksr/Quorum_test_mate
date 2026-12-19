"""Helper to commit approved generated pytest files onto a dedicated branch."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def commit_tests_to_branch(
    *,
    repo_dir: str | Path,
    branch_name: str,
    test_files: list[str],
    commit_message: str,
    dest_subdir: str = "tests/generated",
    push: bool = False,
) -> str:
    """Create branch_name, copy approved test files into repo_dir, commit, and optionally push."""
    if not test_files:
        raise ValueError("No approved test files provided to commit.")
    if branch_name in {"main", "master"}:
        raise ValueError("Refusing to commit generated tests directly to main/master.")

    repo = Path(repo_dir).resolve()
    _git(repo, "checkout", "-B", branch_name)

    target_root = repo / dest_subdir
    target_root.mkdir(parents=True, exist_ok=True)
    copied_rel: list[str] = []
    for raw_path in test_files:
        src = Path(raw_path).resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Approved test file not found: {src}")
        dest = target_root / src.name
        shutil.copy2(src, dest)
        copied_rel.append(str(dest.relative_to(repo)))

    _git(repo, "add", "--", *copied_rel)
    _git(repo, "commit", "-m", commit_message)
    commit_sha = _git(repo, "rev-parse", "HEAD").strip()

    if push:
        _git(repo, "push", "-u", "origin", branch_name)
    return commit_sha


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout
