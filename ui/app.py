"""FastAPI enterprise dashboard, REST API, approval gates, and Git webhook for Testmate."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

from evals.score import run_evals
from jenkins.client import get_jenkins_config
from llm.base import LLMClient
from llm.config import create_llm_client
from manager.agent_steps import AgentRuntime, AgentStrategy
from manager.context_retriever import describe_enterprise_readiness
from manager.products import ProductProfile, build_custom_product, list_products, load_product
from manager.prompts import list_all_prompts
from manager.repo_fetcher import enrich_product_from_context, fetch_repo_context
from manager.test_repo_router import build_run_tags, publish_tests_to_pr, resolve_tests_repo
from manager.webhook import parse_push_event, verify_github_signature
from manager.workflow import WorkflowMode, run_workflow
from models.contracts import RunRequest
from models.runlog import FeedbackRecord, RunStatus, VerdictType
from runlog.store import SqliteRunLogStore, generate_run_id

logger = logging.getLogger("testmate.ui")
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class CustomProductInput(BaseModel):
    """Inline ad-hoc product profile supplied from the UI when no preset matches."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1)
    product_type: Literal["desktop", "web", "api", "hybrid"] = "hybrid"
    jenkins_job: str = "testmate"
    base_url_env: str = "APP_BASE_URL"
    require_human_approval: bool = False


class InspectRepoRequest(BaseModel):
    """Payload accepted by POST /api/inspect to auto-fetch repo diff and framework."""

    model_config = ConfigDict(extra="forbid")

    product_id: str | None = None
    repo_url: str | None = None
    repo_dir: str | None = None


class StartRunRequest(BaseModel):
    """Payload accepted by POST /api/runs."""

    model_config = ConfigDict(extra="forbid")

    product_id: str | None = None
    repo_url: str | None = None
    auto_fetch: bool = True
    custom_product: CustomProductInput | None = None
    repo_ref: str = ""
    repo_dir: str | None = None
    diff_text: str = ""
    mode: WorkflowMode = "placeholder"
    agent_strategy: AgentStrategy = "auto"
    prompt_version: str = "latest"
    strong_model: str | None = None
    cheap_model: str | None = None
    require_approval: bool | None = None
    auto_publish_pr: bool = False


class ApprovalDecisionRequest(BaseModel):
    """Payload accepted by POST /api/runs/{run_id}/approve."""

    model_config = ConfigDict(extra="forbid")

    approved: bool


class FeedbackSubmission(BaseModel):
    """Payload accepted by POST /api/runs/{run_id}/feedback."""

    model_config = ConfigDict(extra="forbid")

    test_id: str = Field(min_length=1)
    verdict: VerdictType
    notes: str = ""
    recorded_by: str = Field(default="qa-team", min_length=1)


@dataclass
class _ApprovalGate:
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool = False


class _UIState:
    def __init__(
        self,
        *,
        store: SqliteRunLogStore,
        reports_dir: Path,
        traces_dir: Path,
        products_dir: Path,
        prompts_dir: Path,
        templates_dir: Path,
        notes_dir: Path,
        webhook_secret: str,
        allow_unsigned: bool,
        strong_client: LLMClient | None,
        cheap_client: LLMClient | None,
    ) -> None:
        self.store = store
        self.reports_dir = reports_dir
        self.traces_dir = traces_dir
        self.products_dir = products_dir
        self.prompts_dir = prompts_dir
        self.templates_dir = templates_dir
        self.notes_dir = notes_dir
        self.webhook_secret = webhook_secret
        self.allow_unsigned = allow_unsigned
        self.strong_client = strong_client
        self.cheap_client = cheap_client
        self.lock = threading.Lock()
        self.approval_gates: dict[str, _ApprovalGate] = {}
        self.run_meta: dict[str, dict[str, Any]] = {}


def create_app(
    *,
    db_path: str | Path | None = None,
    reports_dir: str | Path = ".testmate/reports",
    traces_dir: str | Path = ".testmate/traces",
    products_dir: str | Path = "products",
    prompts_dir: str | Path = "prompts",
    templates_dir: str | Path = "templates",
    notes_dir: str | Path = "notes",
    webhook_secret: str | None = None,
    allow_unsigned: bool = False,
    strong_client: LLMClient | None = None,
    cheap_client: LLMClient | None = None,
) -> FastAPI:
    """Create a configured FastAPI app serving the Testmate dashboard and unified API."""
    secret = (
        webhook_secret
        if webhook_secret is not None
        else (os.getenv("TESTMATE_WEBHOOK_SECRET") or "").strip()
    )
    state = _UIState(
        store=SqliteRunLogStore(db_path=db_path),
        reports_dir=Path(reports_dir),
        traces_dir=Path(traces_dir),
        products_dir=Path(products_dir),
        prompts_dir=Path(prompts_dir),
        templates_dir=Path(templates_dir),
        notes_dir=Path(notes_dir),
        webhook_secret=secret,
        allow_unsigned=allow_unsigned,
        strong_client=strong_client,
        cheap_client=cheap_client,
    )
    templates = Jinja2Templates(directory=str(state.templates_dir))
    app = FastAPI(title="Testmate Enterprise QA Suite", version="2.0.0")

    def _resolve_product(payload: StartRunRequest) -> ProductProfile:
        if payload.custom_product is not None:
            return build_custom_product(
                display_name=payload.custom_product.display_name,
                product_type=payload.custom_product.product_type,
                repo_ref=payload.repo_ref or "HEAD",
                jenkins_job=payload.custom_product.jenkins_job,
                base_url_env=payload.custom_product.base_url_env,
                require_human_approval=payload.custom_product.require_human_approval,
            )
        if payload.product_id:
            try:
                return load_product(payload.product_id, products_dir=state.products_dir)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        products = list_products(state.products_dir)
        return products[0] if products else build_custom_product(display_name="Enterprise App")

    def _spawn_run(
        *,
        run_id: str,
        request_obj: RunRequest,
        product: ProductProfile,
        mode: WorkflowMode,
        agent_strategy: AgentStrategy,
        prompt_version: str,
        repo_dir: Path | None,
        strong_model: str | None,
        cheap_model: str | None,
        require_approval: bool,
        auto_publish_pr: bool = False,
    ) -> None:
        s_client = state.strong_client
        c_client = state.cheap_client
        if mode == "live":
            if strong_model:
                s_client = create_llm_client(tier="strong", model=strong_model)
            if cheap_model:
                c_client = create_llm_client(tier="cheap", model=cheap_model)

        runtime = AgentRuntime(
            strong_client=s_client,
            cheap_client=c_client,
            reports_dir=state.reports_dir,
            traces_dir=state.traces_dir,
            notes_dir=state.notes_dir,
            prompts_dir=state.prompts_dir,
            templates_dir=state.templates_dir,
            product=product,
            prompt_version=prompt_version,
            agent_strategy=agent_strategy,
            repo_dir=repo_dir,
            store=state.store,
        )
        with state.lock:
            state.run_meta[run_id] = {
                "product_id": product.product_id,
                "product_name": product.display_name,
                "mode": mode,
                "agent_strategy": agent_strategy,
                "prompt_version": prompt_version,
                "awaiting_approval": False,
                "report_path": None,
                "drilldown_path": None,
                "written_files": [],
            }

        def _approval_cb(_wf_state: Any) -> bool:
            gate = _ApprovalGate()
            with state.lock:
                state.approval_gates[run_id] = gate
                state.run_meta[run_id]["awaiting_approval"] = True
            decided = gate.event.wait(timeout=3600)
            with state.lock:
                state.approval_gates.pop(run_id, None)
                if run_id in state.run_meta:
                    state.run_meta[run_id]["awaiting_approval"] = False
            return gate.approved if decided else False

        def _bg() -> None:
            try:
                result = run_workflow(
                    request_obj,
                    mode=mode,
                    store=state.store,
                    runtime=runtime,
                    approval_callback=_approval_cb if require_approval else None,
                    run_id=run_id,
                )
                with state.lock:
                    meta = state.run_meta.setdefault(run_id, {})
                    meta["report_path"] = result.report_path
                    meta["drilldown_path"] = runtime.drilldown_path
                    meta["written_files"] = list(runtime.written_files)
                    meta["awaiting_approval"] = False
                if (
                    auto_publish_pr
                    and result.status == RunStatus.PASSED
                    and runtime.written_files
                ):
                    dest_url, _ = resolve_tests_repo(product)
                    pub = publish_tests_to_pr(
                        product_id=product.product_id,
                        run_id=run_id,
                        source_files=runtime.written_files,
                        tests_repo_url=dest_url,
                        repo_ref=request_obj.repo_ref,
                        tags=build_run_tags(product),
                    )
                    state.store.update_run_publish(
                        run_id,
                        tests_repo=pub.tests_repo,
                        pushed_branch=pub.branch_name,
                        pr_url=pub.pr_url,
                    )
            except Exception as exc:
                logger.exception("UI background run %s failed", run_id)
                with state.lock:
                    meta = state.run_meta.setdefault(run_id, {})
                    meta["awaiting_approval"] = False
                    meta["launch_error"] = str(exc)

        threading.Thread(target=_bg, daemon=True, name=f"testmate-{run_id}").start()

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="index.html.j2",
            context={
                "default_strategy": os.getenv("TESTMATE_AGENT_STRATEGY", "auto"),
                "default_prompt_version": os.getenv("TESTMATE_PROMPT_VERSION", "latest"),
            },
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "products": len(list_products(state.products_dir)),
            "prompt_agents": len(list_all_prompts(state.prompts_dir)),
            "default_strategy": os.getenv("TESTMATE_AGENT_STRATEGY", "auto"),
            "default_prompt_version": os.getenv("TESTMATE_PROMPT_VERSION", "latest"),
        }

    @app.get("/api/system-status")
    def api_system_status() -> dict[str, Any]:
        return _check_system_status(products_dir=state.products_dir, prompts_dir=state.prompts_dir)

    @app.post("/api/inspect")
    def api_inspect_repo(payload: InspectRepoRequest) -> dict[str, Any]:
        product: ProductProfile | None = None
        if payload.product_id:
            try:
                product = load_product(payload.product_id, products_dir=state.products_dir)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        ctx = fetch_repo_context(
            product=product,
            repo_url=payload.repo_url,
            repo_dir=payload.repo_dir,
        )
        enriched = (
            enrich_product_from_context(product, ctx)
            if product is not None
            else build_custom_product(
                display_name=ctx.repo_ref.split("@")[0].split("/")[-1],
                product_type=ctx.detected_product_type,
                repo_ref=ctx.repo_ref,
            )
        )
        tests_repo_url, tests_repo_name = resolve_tests_repo(enriched, ctx.recommended_test_stack)
        tags = build_run_tags(enriched, ctx.recommended_test_stack)
        return {
            **ctx.model_dump(mode="json"),
            "tests_repo_url": tests_repo_url,
            "tests_repo": tests_repo_name,
            "tags": tags,
        }

    @app.get("/api/products")
    def api_products() -> list[dict[str, Any]]:
        products = list_products(state.products_dir)
        # Put products with a configured repo_url first so the dashboard auto-fetches immediately.
        products.sort(key=lambda p: (0 if p.repo_url else 1, p.display_name.lower()))
        return [p.model_dump(mode="json") for p in products]

    @app.get("/api/prompts")
    def api_prompts() -> dict[str, list[str]]:
        return list_all_prompts(state.prompts_dir)

    @app.get("/api/tags")
    def api_tags() -> list[str]:
        seen: set[str] = set()
        for rec in state.store.list_runs(limit=100):
            for tag in rec.tags:
                seen.add(tag)
        return sorted(seen)

    @app.get("/api/runs")
    def api_list_runs(limit: int = 25, tag: str | None = None) -> list[dict[str, Any]]:
        capped = max(1, min(limit, 100))
        runs = state.store.list_runs(limit=capped, tag=tag)
        items: list[dict[str, Any]] = []
        with state.lock:
            meta_snapshot = {k: dict(v) for k, v in state.run_meta.items()}
        for rec in runs:
            meta = meta_snapshot.get(rec.run_id, {})
            items.append(
                {
                    **rec.model_dump(mode="json"),
                    "product_name": meta.get("product_name") or rec.product_id or None,
                    "mode": meta.get("mode"),
                    "agent_strategy": meta.get("agent_strategy"),
                    "prompt_version": meta.get("prompt_version"),
                    "awaiting_approval": bool(meta.get("awaiting_approval")),
                }
            )
        return items

    @app.post("/api/runs", status_code=202)
    def api_start_run(payload: StartRunRequest) -> dict[str, Any]:
        if payload.repo_url and not payload.product_id and payload.custom_product is None:
            slug_name = payload.repo_url.rstrip("/").split("/")[-1].removesuffix(".git") or "repo"
            product = build_custom_product(display_name=slug_name, repo_ref=payload.repo_url)
        else:
            product = _resolve_product(payload)

        repo_dir: Path | None = None
        if payload.repo_dir and payload.repo_dir.strip():
            candidate = Path(payload.repo_dir.strip()).expanduser()
            if not candidate.is_dir():
                raise HTTPException(
                    status_code=400, detail=f"repo_dir does not exist: {payload.repo_dir}"
                )
            repo_dir = candidate

        diff_text = payload.diff_text
        repo_ref = payload.repo_ref.strip()
        detected_frameworks: list[str] = []
        if payload.auto_fetch and not diff_text.strip():
            ctx = fetch_repo_context(
                product=product,
                repo_url=payload.repo_url,
                repo_dir=repo_dir,
            )
            product = enrich_product_from_context(product, ctx)
            detected_frameworks = ctx.detected_frameworks
            if not diff_text.strip():
                diff_text = ctx.diff_text
            if not repo_ref:
                repo_ref = ctx.repo_ref

        if not repo_ref:
            repo_ref = product.repo_ref or "HEAD"
        require_approval = (
            payload.require_approval
            if payload.require_approval is not None
            else product.require_human_approval
        )
        run_id = generate_run_id()
        req_obj = RunRequest(
            repo_ref=repo_ref,
            diff_text=diff_text,
            trigger=f"ui:{product.product_id}",
        )
        _spawn_run(
            run_id=run_id,
            request_obj=req_obj,
            product=product,
            mode=payload.mode,
            agent_strategy=payload.agent_strategy,
            prompt_version=payload.prompt_version or "latest",
            repo_dir=repo_dir,
            strong_model=(payload.strong_model or "").strip() or None,
            cheap_model=(payload.cheap_model or "").strip() or None,
            require_approval=require_approval,
            auto_publish_pr=payload.auto_publish_pr,
        )
        tests_repo_url, tests_repo_name = resolve_tests_repo(product)
        return {
            "run_id": run_id,
            "status": "accepted",
            "product_id": product.product_id,
            "repo_ref": repo_ref,
            "detected_frameworks": detected_frameworks,
            "tags": build_run_tags(product),
            "tests_repo": tests_repo_name,
            "tests_repo_url": tests_repo_url,
            "diff_fetched": bool(diff_text.strip()),
            "mode": payload.mode,
            "require_approval": require_approval,
        }

    @app.get("/api/runs/{run_id}")
    def api_get_run(run_id: str) -> dict[str, Any]:
        _validate_run_id(run_id)
        detail = state.store.get_run(run_id)
        with state.lock:
            meta = dict(state.run_meta.get(run_id, {}))
        if detail is None:
            if meta:
                return {"run_id": run_id, "status": "starting", "meta": meta, "steps": []}
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")

        trace_file = _safe_artifact_path(state.traces_dir, f"{run_id}.json")
        tool_trace: list[dict[str, Any]] = []
        if trace_file.is_file():
            try:
                loaded = json.loads(trace_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    tool_trace = loaded
            except json.JSONDecodeError:
                tool_trace = []

        html_exists = _safe_artifact_path(state.reports_dir, f"{run_id}.html").is_file()
        json_exists = _safe_artifact_path(state.reports_dir, f"{run_id}.json").is_file()
        gen_files = _find_generated_py_files(run_id, meta.get("written_files") or [])
        feedback = [f.model_dump(mode="json") for f in state.store.list_feedback(run_id=run_id)]

        return {
            "run": detail.run.model_dump(mode="json"),
            "steps": [s.model_dump(mode="json") for s in detail.steps],
            "meta": meta,
            "awaiting_approval": bool(meta.get("awaiting_approval")),
            "tool_trace": tool_trace,
            "has_html_report": html_exists,
            "has_json_report": json_exists,
            "has_generated_files": bool(gen_files),
            "generated_file_count": len(gen_files),
            "feedback": feedback,
        }

    @app.post("/api/runs/{run_id}/publish-pr")
    def api_publish_pr(run_id: str) -> dict[str, Any]:
        _validate_run_id(run_id)
        detail = state.store.get_run(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")
        with state.lock:
            meta = dict(state.run_meta.get(run_id, {}))
        gen_files = _find_generated_py_files(run_id, meta.get("written_files") or [])
        if not gen_files:
            raise HTTPException(
                status_code=400,
                detail="No generated .py files found for this run (run in live mode first).",
            )
        pid = detail.run.product_id or meta.get("product_id") or "generic_enterprise"
        try:
            product = load_product(pid, products_dir=state.products_dir)
        except FileNotFoundError:
            product = build_custom_product(display_name=pid)
        stack_from_tags = [
            t.split(":", 1)[1] for t in detail.run.tags if t.startswith("stack:")
        ]
        dest_url, _ = resolve_tests_repo(product, stack_from_tags or None)
        try:
            pub = publish_tests_to_pr(
                product_id=pid,
                run_id=run_id,
                source_files=gen_files,
                tests_repo_url=dest_url,
                repo_ref=detail.run.repo_ref,
                tags=detail.run.tags or build_run_tags(product, stack_from_tags or None),
            )
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        state.store.update_run_publish(
            run_id,
            tests_repo=pub.tests_repo,
            pushed_branch=pub.branch_name,
            pr_url=pub.pr_url,
        )
        return pub.model_dump(mode="json")

    @app.post("/api/runs/{run_id}/approve")
    def api_approve_run(run_id: str, payload: ApprovalDecisionRequest) -> dict[str, Any]:
        _validate_run_id(run_id)
        with state.lock:
            gate = state.approval_gates.get(run_id)
        if gate is None:
            raise HTTPException(
                status_code=409,
                detail=f"Run '{run_id}' is not currently waiting for human approval.",
            )
        gate.approved = payload.approved
        gate.event.set()
        return {"run_id": run_id, "approved": payload.approved}

    @app.get("/api/runs/{run_id}/report.html")
    def api_report_html(run_id: str) -> FileResponse:
        _validate_run_id(run_id)
        report_file = _safe_artifact_path(state.reports_dir, f"{run_id}.html")
        if not report_file.is_file():
            raise HTTPException(status_code=404, detail=f"No HTML report for '{run_id}'.")
        return FileResponse(report_file, media_type="text/html; charset=utf-8")

    @app.get("/api/runs/{run_id}/report.json")
    def api_report_json(run_id: str) -> FileResponse:
        _validate_run_id(run_id)
        report_file = _safe_artifact_path(state.reports_dir, f"{run_id}.json")
        if not report_file.is_file():
            raise HTTPException(status_code=404, detail=f"No JSON report for '{run_id}'.")
        return FileResponse(report_file, media_type="application/json")

    @app.post("/api/runs/{run_id}/feedback", status_code=201)
    def api_record_feedback(run_id: str, payload: FeedbackSubmission) -> dict[str, Any]:
        _validate_run_id(run_id)
        if state.store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")
        record = FeedbackRecord(
            run_id=run_id,
            test_id=payload.test_id,
            verdict=payload.verdict,
            notes=payload.notes,
            recorded_by=payload.recorded_by,
            recorded_at=datetime.now(UTC),
        )
        state.store.record_feedback(record)
        return record.model_dump(mode="json")

    @app.post("/api/evals/mock")
    def api_run_mock_evals() -> dict[str, Any]:
        report = run_evals(mode="mock")
        return report.model_dump(mode="json")

    @app.post("/webhook/git", status_code=202)
    async def api_git_webhook(request: Request) -> JSONResponse:
        body = await request.body()
        sig = request.headers.get("X-Hub-Signature-256")
        if state.webhook_secret:
            if not verify_github_signature(
                body=body, signature_header=sig, secret=state.webhook_secret
            ):
                return JSONResponse(status_code=401, content={"error": "invalid signature"})
        elif not state.allow_unsigned:
            return JSONResponse(
                status_code=401,
                content={"error": "TESTMATE_WEBHOOK_SECRET not configured"},
            )
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return JSONResponse(status_code=400, content={"error": f"invalid JSON: {exc}"})
        if not isinstance(payload, dict):
            return JSONResponse(status_code=400, content={"error": "payload must be an object"})

        req_obj = parse_push_event(payload)
        product_id = payload.get("product_id")
        if isinstance(product_id, str) and product_id.strip():
            try:
                product = load_product(product_id.strip(), products_dir=state.products_dir)
            except FileNotFoundError:
                product = build_custom_product(display_name=product_id.strip())
        else:
            products = list_products(state.products_dir)
            product = products[0] if products else build_custom_product(display_name="Webhook Repo")

        mode_raw = str(payload.get("mode") or "placeholder").lower()
        mode: WorkflowMode = "live" if mode_raw == "live" else "placeholder"
        run_id = generate_run_id()
        _spawn_run(
            run_id=run_id,
            request_obj=req_obj,
            product=product,
            mode=mode,
            agent_strategy="auto",
            prompt_version="latest",
            repo_dir=None,
            strong_model=None,
            cheap_model=None,
            require_approval=False,
        )
        return JSONResponse(
            status_code=202,
            content={"status": "accepted", "run_id": run_id, "repo_ref": req_obj.repo_ref},
        )

    return app


def _check_system_status(*, products_dir: Path, prompts_dir: Path) -> dict[str, Any]:
    provider = (os.getenv("LLM_PROVIDER") or "openai").strip().lower()
    model = (os.getenv("LLM_STRONG_MODEL") or "unconfigured").strip()
    base_url = (os.getenv("LLM_BASE_URL") or "").strip().rstrip("/")
    llm_status = "configured"
    llm_hint = ""

    if provider == "openai" and ("11434" in base_url or "ollama" in base_url.lower()):
        root = base_url.removesuffix("/v1")
        try:
            with httpx.Client(timeout=1.5) as client:
                resp = client.get(f"{root}/api/tags")
            if resp.status_code == 200:
                llm_status = "online"
            else:
                llm_status = "offline"
                llm_hint = f"Ollama returned HTTP {resp.status_code}"
        except httpx.HTTPError:
            llm_status = "offline"
            llm_hint = "Start Ollama with: ollama serve"
    else:
        has_key = bool(
            os.getenv("LLM_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("ANTHROPIC_API_KEY")
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
        )
        if not has_key:
            llm_status = "missing_key"
            llm_hint = "Set LLM_API_KEY in .env"

    jenkins_cfg = get_jenkins_config(load_env=False)
    return {
        "products": len(list_products(products_dir)),
        "prompt_agents": len(list_all_prompts(prompts_dir)),
        "llm": {
            "provider": provider,
            "model": model,
            "status": llm_status,
            "hint": llm_hint,
        },
        "jenkins": {
            "status": "live" if jenkins_cfg else "dry-run",
            "job": jenkins_cfg.job_name if jenkins_cfg else "local-stub",
        },
        "context_engine": describe_enterprise_readiness(),
    }


def _find_generated_py_files(run_id: str, tracked: list[str]) -> list[str]:
    existing = [p for p in tracked if Path(p).is_file() and p.endswith(".py")]
    if existing:
        return existing
    folder = Path(".testmate/generated") / run_id
    if not folder.is_dir():
        return []
    return sorted(
        str(p)
        for p in folder.rglob("*.py")
        if p.is_file() and not any(ch in p.name for ch in '<>:"|?*')
    )


def _validate_run_id(run_id: str) -> None:
    if not _SAFE_RUN_ID_RE.match(run_id):
        raise HTTPException(status_code=400, detail="Invalid run_id format.")


def _safe_artifact_path(base_dir: Path, filename: str) -> Path:
    root = base_dir.resolve()
    target = (root / filename).resolve()
    if root not in target.parents:
        raise HTTPException(status_code=400, detail="Invalid artifact path.")
    return target


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for the Testmate FastAPI dashboard."""
    parser = argparse.ArgumentParser(
        prog="testmate-ui",
        description="Start the Testmate multi-product FastAPI dashboard and unified API.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000).")
    parser.add_argument("--db", default=None, help="Optional SQLite runlog path.")
    parser.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="Allow unsigned /webhook/git calls for local testing when secret is unset.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the Testmate enterprise web UI with uvicorn."""
    load_dotenv()
    level_name = os.getenv("TESTMATE_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    app = create_app(db_path=args.db, allow_unsigned=args.allow_unsigned)
    print(f"Testmate Enterprise UI running at http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level=level_name.lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
