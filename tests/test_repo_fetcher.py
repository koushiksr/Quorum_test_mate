"""Tests for auto-fetching repo commits, diffs, and framework detection."""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from manager.products import load_product
from manager.repo_fetcher import (
    detect_frameworks_from_files,
    enrich_product_from_context,
    fetch_repo_context,
    parse_github_slug,
)
from ui.app import create_app


def test_parse_github_slug_variants() -> None:
    assert parse_github_slug("https://github.com/koushiksr/ai_job_bot") == (
        "koushiksr",
        "ai_job_bot",
    )
    assert parse_github_slug("https://github.com/org/repo.git") == ("org", "repo")
    assert parse_github_slug("git@github.com:org/repo.git") == ("org", "repo")
    assert parse_github_slug("org/repo") == ("org", "repo")
    assert parse_github_slug("/local/path/to/repo") is None
    assert parse_github_slug("https://gitlab.com/org/repo") is None


def test_detect_frameworks_from_files_multiple_stacks() -> None:
    fw, ptype, stack, existing, warnings = detect_frameworks_from_files(
        ["next.config.ts", "capacitor.config.ts", "package.json", "tsconfig.json"],
        package_json={
            "dependencies": {"next": "15.0.0", "react": "19.0.0"},
            "devDependencies": {"@playwright/test": "^1.0.0", "typescript": "^5.0.0"},
        },
        has_api_routes=True,
    )
    assert "Next.js" in fw
    assert "Capacitor" in fw
    assert "TypeScript" in fw
    assert ptype == "hybrid"
    assert stack == ["pytest", "selenium", "requests"]
    assert "playwright" in existing
    assert any("Selenium" in w for w in warnings)

    fw_win, ptype_win, stack_win, _, _ = detect_frameworks_from_files(["Client.sln", "App.csproj"])
    assert "Windows Desktop (.NET)" in fw_win
    assert ptype_win == "desktop"
    assert stack_win == ["pytest", "pywinauto"]

    fw_py, ptype_py, stack_py, existing_py, _ = detect_frameworks_from_files(
        ["pyproject.toml"],
        pyproject_text="[project]\ndependencies = ['fastapi', 'pytest']\n",
    )
    assert "FastAPI" in fw_py
    assert ptype_py == "api"
    assert stack_py == ["pytest", "requests"]
    assert "pytest" in existing_py


def test_fetch_repo_context_github_api_mock() -> None:
    pkg_raw = json.dumps({"dependencies": {"next": "15.0.0"}, "devDependencies": {}}).encode()
    pkg_b64 = base64.b64encode(pkg_raw).decode("ascii")
    sample_diff = (
        "diff --git a/src/app/api/ping/route.ts b/src/app/api/ping/route.ts\n"
        "+export async function GET() { return new Response('ok'); }\n"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "/commits?per_page=1" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "17ce97b68e5e4670e634fcef9cf77e37e64a59ce",
                        "commit": {
                            "author": {"name": "dev"},
                            "message": "Update ping route\nMore details",
                        },
                    }
                ],
            )
        if "/commits/17ce97b" in url:
            return httpx.Response(200, text=sample_diff)
        if url.endswith("/contents"):
            return httpx.Response(
                200,
                json=[{"name": "next.config.ts"}, {"name": "package.json"}],
            )
        if url.endswith("/contents/package.json"):
            return httpx.Response(200, json={"encoding": "base64", "content": pkg_b64})
        return httpx.Response(404)

    ctx = fetch_repo_context(
        repo_url="https://github.com/koushiksr/ai_job_bot",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert ctx.source == "github_api"
    assert ctx.repo_ref == "koushiksr/ai_job_bot@17ce97b"
    assert ctx.latest_commit_message == "Update ping route"
    assert ctx.changed_files == ["src/app/api/ping/route.ts"]
    assert "Next.js" in ctx.detected_frameworks
    assert "selenium" in ctx.recommended_test_stack

    enriched = enrich_product_from_context(load_product("generic_enterprise"), ctx)
    assert enriched.repo_ref == "koushiksr/ai_job_bot@17ce97b"
    assert "Next.js" in enriched.description


def test_local_repo_auto_fetch_and_ui_endpoints(tmp_path: Path) -> None:
    repo = tmp_path / "demo_api"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Bot"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "b@example.com"], cwd=repo, check=True)
    (repo / "requirements.txt").write_text("fastapi\npytest\n", encoding="utf-8")
    subprocess.run(["git", "add", "requirements.txt"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "Add fastapi"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    app = create_app(
        db_path=tmp_path / "ui.db",
        reports_dir=tmp_path / "reports",
        traces_dir=tmp_path / "traces",
    )
    client = TestClient(app)

    status = client.get("/api/system-status")
    assert status.status_code == 200
    assert "llm" in status.json() and "jenkins" in status.json()

    inspected = client.post("/api/inspect", json={"repo_url": str(repo)})
    assert inspected.status_code == 200
    data = inspected.json()
    assert data["source"] == "local_git"
    assert "FastAPI" in data["detected_frameworks"]
    assert "fastapi" in data["diff_text"]

    started = client.post(
        "/api/runs",
        json={"repo_url": str(repo), "mode": "placeholder", "auto_fetch": True},
    )
    assert started.status_code == 202
    body = started.json()
    assert body["diff_fetched"] is True
    assert "FastAPI" in body["detected_frameworks"]
