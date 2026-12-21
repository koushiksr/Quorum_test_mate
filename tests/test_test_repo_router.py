"""Tests for independent test-repo routing, tagging, SQLite migration, and PR publishing."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manager.products import build_custom_product, load_product
from manager.test_repo_router import (
    PublishResult,
    build_run_tags,
    publish_tests_to_pr,
    resolve_tests_repo,
)
from models.runlog import RunRecord, RunStatus
from runlog.store import SqliteRunLogStore
from ui.app import create_app


def test_resolve_tests_repo_and_build_run_tags() -> None:
    web_prod = load_product("ai_job_bot")
    web_url, web_name = resolve_tests_repo(web_prod)
    assert web_name == "koushiksr/testmate-tests-web-selenium"
    assert "testmate-tests-web-selenium" in web_url

    desk_prod = load_product("windows_desktop_sample")
    _, desk_name = resolve_tests_repo(desk_prod)
    assert desk_name == "koushiksr/testmate-tests-windows-desktop"

    api_custom = build_custom_product(display_name="Billing API", product_type="api")
    _, api_name = resolve_tests_repo(api_custom)
    assert api_name == "koushiksr/testmate-tests-api"

    tags = build_run_tags(web_prod, ["pytest", "selenium", "requests", "pytest"])
    assert tags == ["product:ai_job_bot", "stack:pytest", "stack:selenium", "stack:requests"]


def test_publish_tests_to_pr_creates_branch_meta_and_pr(tmp_path: Path) -> None:
    src = tmp_path / "test_login.py"
    src.write_text("def test_login() -> None:\n    assert 200 == 200\n", encoding="utf-8")

    commands: list[list[str]] = []

    def fake_runner(cmd: list[str], cwd: Path | None) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        if cmd[:2] == ["git", "clone"]:
            target = Path(cmd[-1])
            (target / ".git").mkdir(parents=True)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, "abc123def456\n", "")
        if cmd[:3] == ["gh", "pr", "create"]:
            return subprocess.CompletedProcess(
                cmd, 0, "https://github.com/koushiksr/testmate-tests-web-selenium/pull/7\n", ""
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = publish_tests_to_pr(
        product_id="ai_job_bot",
        run_id="run-20261221-test",
        source_files=[str(src)],
        tests_repo_url="https://github.com/koushiksr/testmate-tests-web-selenium",
        repo_ref="koushiksr/ai_job_bot@17ce97b",
        tags=["product:ai_job_bot", "stack:pytest", "stack:selenium"],
        cache_dir=tmp_path / "cache",
        runner=fake_runner,
    )
    assert res.status == "pr_opened"
    assert res.branch_name == "testmate/ai_job_bot/run-20261221-test"
    assert res.pr_url.endswith("/pull/7")
    assert any(c[:3] == ["git", "push", "-u"] for c in commands)
    assert any(c[:3] == ["gh", "pr", "create"] for c in commands)

    copied_meta = (
        tmp_path
        / "cache"
        / "koushiksr_testmate-tests-web-selenium"
        / "tests"
        / "ai_job_bot"
        / "TESTMATE_META.json"
    )
    meta = json.loads(copied_meta.read_text(encoding="utf-8"))
    assert meta["product_id"] == "ai_job_bot"
    assert "stack:selenium" in meta["tags"]


def test_publish_tests_blocks_unsafe_filenames(tmp_path: Path) -> None:
    bad = tmp_path / "test_bad.py"
    bad.write_text("x = 1\n", encoding="utf-8")
    # Simulate an unsafe filename directly via _safe_filename.
    from manager.test_repo_router import _safe_filename

    with pytest.raises(ValueError, match="Unsafe"):
        _safe_filename("test_<feature>.py")


def test_sqlite_store_migrates_legacy_runs_table_and_filters_by_tag(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE runs (
            run_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            trigger TEXT NOT NULL,
            repo_ref TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            duration_ms REAL NOT NULL DEFAULT 0.0,
            error TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO runs VALUES ('old-1', 'passed', 'manual', 'main', "
        "'2026-12-01T00:00:00+00:00', NULL, 12.0, NULL)"
    )
    conn.commit()
    conn.close()

    store = SqliteRunLogStore(db_path)
    from datetime import UTC, datetime

    store.create_run(
        RunRecord(
            run_id="new-web",
            status=RunStatus.PASSED,
            trigger="ui:ai_job_bot",
            repo_ref="ai_job_bot@17ce97b",
            product_id="ai_job_bot",
            tags=["product:ai_job_bot", "stack:pytest", "stack:selenium"],
            tests_repo="koushiksr/testmate-tests-web-selenium",
            started_at=datetime.now(UTC),
        )
    )
    store.create_run(
        RunRecord(
            run_id="new-desk",
            status=RunStatus.PASSED,
            trigger="ui:windows_desktop_sample",
            repo_ref="main",
            product_id="windows_desktop_sample",
            tags=["product:windows_desktop_sample", "stack:pytest", "stack:pywinauto"],
            tests_repo="koushiksr/testmate-tests-windows-desktop",
            started_at=datetime.now(UTC),
        )
    )
    store.update_run_publish(
        "new-web",
        tests_repo="koushiksr/testmate-tests-web-selenium",
        pushed_branch="testmate/ai_job_bot/new-web",
        pr_url="https://github.com/koushiksr/testmate-tests-web-selenium/pull/1",
    )

    assert len(store.list_runs(limit=10)) == 3
    assert [r.run_id for r in store.list_runs(tag="stack:selenium")] == ["new-web"]
    assert [r.run_id for r in store.list_runs(tag="stack:pywinauto")] == ["new-desk"]
    assert store.get_run("new-web").run.pr_url.endswith("/pull/1")  # type: ignore[union-attr]


def test_ui_tags_filter_and_publish_pr_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(db_path=tmp_path / "ui.db")
    client = TestClient(app)

    started = client.post(
        "/api/runs",
        json={"product_id": "windows_desktop_sample", "mode": "placeholder"},
    )
    assert started.status_code == 202
    run_id = started.json()["run_id"]
    assert "stack:pywinauto" in started.json()["tags"]
    assert started.json()["tests_repo"] == "koushiksr/testmate-tests-windows-desktop"

    import time

    for _ in range(40):
        detail = client.get(f"/api/runs/{run_id}").json()
        if (detail.get("run") or {}).get("status") == "passed":
            break
        time.sleep(0.05)

    assert "stack:pywinauto" in client.get("/api/tags").json()
    filtered = client.get("/api/runs?tag=stack:pywinauto").json()
    assert any(r["run_id"] == run_id for r in filtered)

    gen_dir = Path(".testmate/generated") / run_id
    gen_dir.mkdir(parents=True, exist_ok=True)
    test_file = gen_dir / "test_smoke.py"
    test_file.write_text("def test_ok() -> None:\n    assert 1 == 1\n", encoding="utf-8")

    monkeypatch.setattr(
        "ui.app.publish_tests_to_pr",
        lambda **_kw: PublishResult(
            tests_repo="koushiksr/testmate-tests-windows-desktop",
            tests_repo_url="https://github.com/koushiksr/testmate-tests-windows-desktop",
            branch_name=f"testmate/windows_desktop_sample/{run_id}",
            commit_sha="deadbeef",
            files_copied=["tests/windows_desktop_sample/test_smoke.py"],
            pr_url="https://github.com/koushiksr/testmate-tests-windows-desktop/pull/3",
            status="pr_opened",
        ),
    )
    try:
        pub = client.post(f"/api/runs/{run_id}/publish-pr")
        assert pub.status_code == 200
        assert pub.json()["pr_url"].endswith("/pull/3")
        assert client.get(f"/api/runs/{run_id}").json()["run"]["pr_url"].endswith("/pull/3")
    finally:
        import shutil

        shutil.rmtree(gen_dir, ignore_errors=True)
