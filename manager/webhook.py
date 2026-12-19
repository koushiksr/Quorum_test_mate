"""Git webhook receiver (stdlib ThreadingHTTPServer) that triggers Testmate runs (Stage 7)."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from dotenv import load_dotenv

from manager.workflow import WorkflowMode, run_workflow
from models.contracts import RunRequest
from runlog.store import SqliteRunLogStore

logger = logging.getLogger("testmate.webhook")


def verify_github_signature(
    *,
    body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify GitHub X-Hub-Signature-256 HMAC header using constant-time comparison."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def parse_push_event(payload: dict[str, Any]) -> RunRequest:
    """Convert a GitHub push webhook payload into a Testmate RunRequest."""
    repo = (payload.get("repository") or {}).get("full_name") or "unknown/repo"
    sha = str(payload.get("after") or payload.get("ref") or "HEAD")[:12]
    diff_text = str(payload.get("diff_text") or "")
    return RunRequest(
        repo_ref=f"{repo}@{sha}",
        diff_text=diff_text,
        trigger="webhook:git-push",
    )


def create_webhook_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    mode: WorkflowMode = "placeholder",
    secret: str = "",
    allow_unsigned: bool = False,
    db_path: str | None = None,
) -> ThreadingHTTPServer:
    """Build a ThreadingHTTPServer handling GET /health and POST /webhook/git."""
    store = SqliteRunLogStore(db_path=db_path)

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "mode": mode})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/webhook/git":
                self._send_json(404, {"error": "not found"})
                return

            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length)
            sig = self.headers.get("X-Hub-Signature-256")
            if secret:
                if not verify_github_signature(body=body, signature_header=sig, secret=secret):
                    self._send_json(401, {"error": "invalid webhook signature"})
                    return
            elif not allow_unsigned:
                self._send_json(
                    401,
                    {"error": "TESTMATE_WEBHOOK_SECRET not set (pass --allow-unsigned for dev)"},
                )
                return

            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"invalid JSON payload: {exc}"})
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"error": "JSON payload must be an object"})
                return

            req = parse_push_event(payload)

            def _run_bg() -> None:
                try:
                    result = run_workflow(req, mode=mode, store=store)
                    logger.info(
                        "webhook run finished: run_id=%s status=%s",
                        result.run_id,
                        result.status.value,
                    )
                except Exception:
                    logger.exception("webhook run failed for %s", req.repo_ref)

            threading.Thread(target=_run_bg, daemon=True).start()
            self._send_json(
                202,
                {"status": "accepted", "repo_ref": req.repo_ref, "mode": mode},
            )

        def log_message(self, format: str, *args: Any) -> None:
            logger.info("webhook http: " + format, *args)

        def _send_json(self, code: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return ThreadingHTTPServer((host, port), _Handler)


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running the Git webhook server."""
    parser = argparse.ArgumentParser(
        prog="testmate-webhook",
        description="Start the Git push webhook receiver that triggers Testmate runs.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8080, help="Port to listen on (default: 8080).")
    parser.add_argument(
        "--mode",
        choices=("placeholder", "live"),
        default="placeholder",
        help="Workflow mode triggered by incoming webhooks.",
    )
    parser.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="Allow unsigned local requests when TESTMATE_WEBHOOK_SECRET is unset.",
    )
    parser.add_argument("--db", default=None, help="Optional SQLite runlog path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Serve GET /health and POST /webhook/git until interrupted."""
    load_dotenv()
    level_name = os.getenv("TESTMATE_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    secret = (os.getenv("TESTMATE_WEBHOOK_SECRET") or "").strip()
    if not secret and not args.allow_unsigned:
        logger.warning(
            "TESTMATE_WEBHOOK_SECRET is unset; requests will be rejected with 401 "
            "unless --allow-unsigned is passed."
        )
    server = create_webhook_server(
        host=args.host,
        port=args.port,
        mode=args.mode,
        secret=secret,
        allow_unsigned=args.allow_unsigned,
        db_path=args.db,
    )
    print(f"Testmate webhook listening on http://{args.host}:{args.port} (mode={args.mode})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down webhook server.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
