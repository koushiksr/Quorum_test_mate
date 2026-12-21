"""Run log interface and SQLite implementation (replaceable by Postgres later)."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from dotenv import load_dotenv

from models.runlog import (
    FeedbackRecord,
    RunDetail,
    RunRecord,
    RunStatus,
    StepRecord,
    StepStatus,
    VerdictType,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    trigger TEXT NOT NULL,
    repo_ref TEXT NOT NULL,
    product_id TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    tests_repo TEXT NOT NULL DEFAULT '',
    pushed_branch TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms REAL NOT NULL DEFAULT 0.0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS steps (
    run_id TEXT NOT NULL,
    step_order INTEGER NOT NULL,
    step_name TEXT NOT NULL,
    status TEXT NOT NULL,
    input_json TEXT NOT NULL,
    output_json TEXT,
    model_used TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    token_cost REAL NOT NULL DEFAULT 0.0,
    duration_ms REAL NOT NULL DEFAULT 0.0,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    PRIMARY KEY (run_id, step_order),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    test_id TEXT NOT NULL,
    verdict TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);
"""


def default_db_path() -> Path:
    """Resolve the SQLite database path from environment variables."""
    load_dotenv()
    raw = os.getenv("TESTMATE_DB_PATH", ".testmate/runlog.db").strip()
    return Path(raw or ".testmate/runlog.db")


def generate_run_id() -> str:
    """Create a chronologically sortable unique run identifier."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"run-{stamp}-{uuid4().hex[:8]}"


class RunLogStore(Protocol):
    """Storage contract for run logs so backends (SQLite, Postgres) can swap cleanly."""

    def initialize(self) -> None: ...

    def create_run(self, run: RunRecord) -> None: ...

    def finish_run(
        self,
        run_id: str,
        status: RunStatus,
        finished_at: datetime,
        duration_ms: float,
        error: str | None = None,
    ) -> None: ...

    def record_step(self, step: StepRecord) -> None: ...

    def get_run(self, run_id: str) -> RunDetail | None: ...

    def list_runs(self, limit: int = 20, tag: str | None = None) -> list[RunRecord]: ...

    def update_run_publish(
        self,
        run_id: str,
        *,
        tests_repo: str,
        pushed_branch: str,
        pr_url: str,
    ) -> None: ...

    def record_feedback(self, feedback: FeedbackRecord) -> None: ...

    def list_feedback(self, run_id: str | None = None) -> list[FeedbackRecord]: ...


class SqliteRunLogStore:
    """SQLite-backed implementation of RunLogStore."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = Path(":memory:") if self._is_memory else (
            Path(db_path) if db_path is not None else default_db_path()
        )
        self._memory_conn: sqlite3.Connection | None = None
        if self._is_memory:
            self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._memory_conn.row_factory = sqlite3.Row
            self._memory_conn.execute("PRAGMA foreign_keys = ON;")
        self.initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._memory_conn is not None:
            with self._memory_conn:
                yield self._memory_conn
            return

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create tables if they do not exist and migrate older runs schemas safely."""
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(runs)").fetchall()
            }
            migrations = (
                ("product_id", "TEXT NOT NULL DEFAULT ''"),
                ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("tests_repo", "TEXT NOT NULL DEFAULT ''"),
                ("pushed_branch", "TEXT NOT NULL DEFAULT ''"),
                ("pr_url", "TEXT NOT NULL DEFAULT ''"),
            )
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE runs ADD COLUMN {col_name} {col_def}")

    def create_run(self, run: RunRecord) -> None:
        """Insert a newly started run record."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, status, trigger, repo_ref, product_id, tags_json,
                    tests_repo, pushed_branch, pr_url, started_at, finished_at, duration_ms, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.status.value,
                    run.trigger,
                    run.repo_ref,
                    run.product_id,
                    json.dumps(run.tags),
                    run.tests_repo,
                    run.pushed_branch,
                    run.pr_url,
                    _to_iso(run.started_at),
                    _to_iso(run.finished_at) if run.finished_at else None,
                    run.duration_ms,
                    run.error,
                ),
            )

    def update_run_publish(
        self,
        run_id: str,
        *,
        tests_repo: str,
        pushed_branch: str,
        pr_url: str,
    ) -> None:
        """Record destination test repository, branch, and PR URL for a run."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE runs
                SET tests_repo = ?, pushed_branch = ?, pr_url = ?
                WHERE run_id = ?
                """,
                (tests_repo, pushed_branch, pr_url, run_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Unknown run_id: {run_id}")

    def finish_run(
        self,
        run_id: str,
        status: RunStatus,
        finished_at: datetime,
        duration_ms: float,
        error: str | None = None,
    ) -> None:
        """Update run status, duration, and optional error when a run concludes."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE runs
                SET status = ?, finished_at = ?, duration_ms = ?, error = ?
                WHERE run_id = ?
                """,
                (status.value, _to_iso(finished_at), duration_ms, error, run_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Unknown run_id: {run_id}")

    def record_step(self, step: StepRecord) -> None:
        """Insert or update a step record under its run_id and step_order."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO steps (
                    run_id, step_order, step_name, status, input_json, output_json,
                    model_used, input_tokens, output_tokens, token_cost, duration_ms,
                    error, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, step_order) DO UPDATE SET
                    step_name = excluded.step_name,
                    status = excluded.status,
                    input_json = excluded.input_json,
                    output_json = excluded.output_json,
                    model_used = excluded.model_used,
                    input_tokens = excluded.input_tokens,
                    output_tokens = excluded.output_tokens,
                    token_cost = excluded.token_cost,
                    duration_ms = excluded.duration_ms,
                    error = excluded.error,
                    started_at = excluded.started_at,
                    finished_at = excluded.finished_at
                """,
                (
                    step.run_id,
                    step.step_order,
                    step.step_name,
                    step.status.value,
                    json.dumps(step.input_data, default=str),
                    (
                        json.dumps(step.output_data, default=str)
                        if step.output_data is not None
                        else None
                    ),
                    step.model_used,
                    step.input_tokens,
                    step.output_tokens,
                    step.token_cost,
                    step.duration_ms,
                    step.error,
                    _to_iso(step.started_at),
                    _to_iso(step.finished_at) if step.finished_at else None,
                ),
            )

    def get_run(self, run_id: str) -> RunDetail | None:
        """Fetch a run and all of its ordered steps, or None if not found."""
        with self._connect() as conn:
            run_row = conn.execute(
                "SELECT * FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                return None

            step_rows = conn.execute(
                "SELECT * FROM steps WHERE run_id = ? ORDER BY step_order ASC",
                (run_id,),
            ).fetchall()

        return RunDetail(
            run=_row_to_run(run_row),
            steps=[_row_to_step(row) for row in step_rows],
        )

    def list_runs(self, limit: int = 20, tag: str | None = None) -> list[RunRecord]:
        """List recent runs ordered newest first, optionally filtered by an exact tag."""
        with self._connect() as conn:
            fetch_limit = max(limit * 4, 200) if tag else limit
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?",
                (fetch_limit,),
            ).fetchall()
        records = [_row_to_run(row) for row in rows]
        if tag:
            needle = tag.strip().lower()
            records = [
                r
                for r in records
                if any(t.lower() == needle for t in r.tags) or r.product_id.lower() == needle
            ][:limit]
        return records

    def record_feedback(self, feedback: FeedbackRecord) -> None:
        """Persist a QA verdict (real_bug, flaky, wrong_diagnosis) under a run ID."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO feedback (run_id, test_id, verdict, notes, recorded_by, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    feedback.run_id,
                    feedback.test_id,
                    feedback.verdict.value,
                    feedback.notes,
                    feedback.recorded_by,
                    _to_iso(feedback.recorded_at),
                ),
            )

    def list_feedback(self, run_id: str | None = None) -> list[FeedbackRecord]:
        """List recorded QA verdicts, optionally filtered by run_id."""
        with self._connect() as conn:
            if run_id:
                rows = conn.execute(
                    "SELECT * FROM feedback WHERE run_id = ? ORDER BY recorded_at DESC",
                    (run_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM feedback ORDER BY recorded_at DESC"
                ).fetchall()
        return [
            FeedbackRecord(
                run_id=row["run_id"],
                test_id=row["test_id"],
                verdict=VerdictType(row["verdict"]),
                notes=row["notes"],
                recorded_by=row["recorded_by"],
                recorded_at=_from_iso(row["recorded_at"]) or datetime.now(UTC),
            )
            for row in rows
        ]


def _to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _from_iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value)


def _row_to_run(row: sqlite3.Row) -> RunRecord:
    raw_tags = row["tags_json"] if "tags_json" in row.keys() else "[]"
    try:
        parsed_tags = json.loads(raw_tags) if raw_tags else []
    except json.JSONDecodeError:
        parsed_tags = []
    return RunRecord(
        run_id=row["run_id"],
        status=RunStatus(row["status"]),
        trigger=row["trigger"],
        repo_ref=row["repo_ref"],
        product_id=row["product_id"] if "product_id" in row.keys() else "",
        tags=[str(t) for t in parsed_tags] if isinstance(parsed_tags, list) else [],
        tests_repo=row["tests_repo"] if "tests_repo" in row.keys() else "",
        pushed_branch=row["pushed_branch"] if "pushed_branch" in row.keys() else "",
        pr_url=row["pr_url"] if "pr_url" in row.keys() else "",
        started_at=_from_iso(row["started_at"]) or datetime.now(UTC),
        finished_at=_from_iso(row["finished_at"]),
        duration_ms=float(row["duration_ms"]),
        error=row["error"],
    )


def _row_to_step(row: sqlite3.Row) -> StepRecord:
    output_raw = row["output_json"]
    return StepRecord(
        run_id=row["run_id"],
        step_order=int(row["step_order"]),
        step_name=row["step_name"],
        status=StepStatus(row["status"]),
        input_data=json.loads(row["input_json"]),
        output_data=json.loads(output_raw) if output_raw is not None else None,
        model_used=row["model_used"],
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        token_cost=float(row["token_cost"]),
        duration_ms=float(row["duration_ms"]),
        error=row["error"],
        started_at=_from_iso(row["started_at"]) or datetime.now(UTC),
        finished_at=_from_iso(row["finished_at"]),
    )
