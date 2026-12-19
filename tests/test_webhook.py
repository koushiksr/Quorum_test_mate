"""Tests for Stage 7 Git push webhook signature verification and run triggering."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from pathlib import Path

import httpx

from manager.webhook import create_webhook_server, parse_push_event, verify_github_signature
from runlog.store import SqliteRunLogStore


def test_verify_github_signature_and_parse_push_event() -> None:
    body = b'{"repository":{"full_name":"koushiksr/ai_job_bot"},"after":"17ce97b123456789"}'
    secret = "whsec_test_123"
    valid_sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_github_signature(body=body, signature_header=valid_sig, secret=secret) is True
    assert verify_github_signature(body=body, signature_header="sha256=bad", secret=secret) is False
    assert verify_github_signature(body=body, signature_header=None, secret=secret) is False

    req = parse_push_event(json.loads(body))
    assert req.repo_ref == "koushiksr/ai_job_bot@17ce97b12345"
    assert req.trigger == "webhook:git-push"


def test_webhook_server_validates_hmac_and_triggers_run(tmp_path: Path) -> None:
    db_path = tmp_path / "webhook.db"
    secret = "my-secret"
    server = create_webhook_server(
        host="127.0.0.1",
        port=0,
        mode="placeholder",
        secret=secret,
        db_path=str(db_path),
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        health = httpx.get(f"http://127.0.0.1:{port}/health", timeout=5.0)
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        payload = json.dumps(
            {
                "repository": {"full_name": "org/app"},
                "after": "abcdef1234567890",
                "diff_text": "diff --git a/a.py b/a.py",
            }
        ).encode("utf-8")

        unauthorized = httpx.post(
            f"http://127.0.0.1:{port}/webhook/git",
            content=payload,
            headers={"Content-Type": "application/json"},
            timeout=5.0,
        )
        assert unauthorized.status_code == 401

        sig = "sha256=" + hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
        accepted = httpx.post(
            f"http://127.0.0.1:{port}/webhook/git",
            content=payload,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
            timeout=5.0,
        )
        assert accepted.status_code == 202
        assert accepted.json()["repo_ref"] == "org/app@abcdef123456"

        store = SqliteRunLogStore(db_path)
        for _ in range(30):
            runs = store.list_runs()
            if runs and runs[0].finished_at is not None:
                break
            time.sleep(0.05)

        runs = store.list_runs()
        assert len(runs) == 1
        assert runs[0].trigger == "webhook:git-push"
        assert runs[0].status.value == "passed"
    finally:
        server.shutdown()
        server.server_close()
