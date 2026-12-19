"""CLI command for recording and listing QA team verdicts on failures (Stage 6)."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime

from models.runlog import FeedbackRecord, VerdictType
from runlog.store import SqliteRunLogStore


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for QA feedback recording."""
    parser = argparse.ArgumentParser(
        prog="testmate-feedback",
        description="Record or list QA verdicts (real_bug, flaky, wrong_diagnosis) on failures.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="Record a QA verdict for a run and test ID.")
    rec.add_argument("run_id", help="Run ID associated with the failure.")
    rec.add_argument("test_id", help="Failing test identifier.")
    rec.add_argument(
        "--verdict",
        required=True,
        choices=[v.value for v in VerdictType],
        help="QA verdict classification.",
    )
    rec.add_argument("--notes", default="", help="Optional short explanation from QA.")
    rec.add_argument("--by", default="qa", dest="recorded_by", help="Reviewer name or handle.")
    rec.add_argument("--db", default=None, help="Optional SQLite runlog path.")

    lst = sub.add_parser("list", help="List recorded QA verdicts.")
    lst.add_argument("--run-id", default=None, help="Filter verdicts by run ID.")
    lst.add_argument("--db", default=None, help="Optional SQLite runlog path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the feedback CLI subcommand."""
    parser = build_parser()
    args = parser.parse_args(argv)
    store = SqliteRunLogStore(db_path=args.db)

    if args.command == "record":
        if store.get_run(args.run_id) is None:
            print(f"Error: run_id '{args.run_id}' not found in {store.db_path}.", file=sys.stderr)
            return 1
        record = FeedbackRecord(
            run_id=args.run_id,
            test_id=args.test_id,
            verdict=VerdictType(args.verdict),
            notes=args.notes,
            recorded_by=args.recorded_by,
            recorded_at=datetime.now(UTC),
        )
        store.record_feedback(record)
        print(
            f"Recorded verdict '{record.verdict.value}' for {record.test_id} "
            f"(run={record.run_id}, by={record.recorded_by})."
        )
        return 0

    items = store.list_feedback(run_id=args.run_id)
    if not items:
        print("No feedback verdicts recorded.")
        return 0
    for item in items:
        note_suffix = f" | note: {item.notes}" if item.notes else ""
        print(
            f"[{item.verdict.value:<15}] {item.run_id} | {item.test_id} "
            f"(by={item.recorded_by}){note_suffix}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
