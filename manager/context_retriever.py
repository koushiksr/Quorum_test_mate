"""Modular read-only context retrieval engine with Dell-ready enterprise connector hooks."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from runlog.store import RunLogStore

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_SECTION_RE = re.compile(r"(?=^#{1,3}\s+)", re.MULTILINE)
_ALWAYS_INCLUDE_FILES = ("test_conventions.md", "known_flaky_tests.md")


class ContextSnippet(BaseModel):
    """Single ranked, sourced piece of context fed to a QA Team specialist."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1)
    category: Literal["playbook", "feedback", "history", "enterprise"]
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)
    score: float = Field(default=0.0, ge=0.0)


class ContextBundle(BaseModel):
    """Compact, budgeted context package assembled deterministically before each LLM call."""

    model_config = ConfigDict(extra="forbid")

    query_terms: list[str] = Field(default_factory=list)
    snippets: list[ContextSnippet] = Field(default_factory=list)
    dropped_count: int = Field(default=0, ge=0)
    connectors_active: list[str] = Field(default_factory=list)

    def render_notes_block(self) -> str:
        """Render ranked snippets into a compact, source-cited prompt section."""
        if not self.snippets:
            return "(no relevant context snippets found)"
        blocks = [
            f"--- [{s.category}] {s.source} ({s.title}) ---\n{s.content.strip()}"
            for s in self.snippets
        ]
        if self.dropped_count:
            blocks.append(f"({self.dropped_count} lower-relevance section(s) omitted for focus)")
        return "\n\n".join(blocks)


class ContextRetriever(Protocol):
    """Pluggable read-only context source (Playbook, RunLog, Jira, Confluence, Artifactory)."""

    name: str

    def retrieve(self, *, query: str, limit: int = 4) -> list[ContextSnippet]: ...


class DellEnterpriseConfig(BaseModel):
    """Sanitized configuration for optional internal Dell enterprise connectors."""

    model_config = ConfigDict(extra="forbid")

    jira_url: str = ""
    ado_url: str = ""
    confluence_url: str = ""
    artifactory_url: str = ""
    has_auth_token: bool = False

    def active_connectors(self) -> list[str]:
        active: list[str] = []
        if self.jira_url:
            active.append("jira")
        if self.ado_url:
            active.append("ado")
        if self.confluence_url:
            active.append("confluence")
        if self.artifactory_url:
            active.append("artifactory")
        return active


def get_enterprise_config() -> DellEnterpriseConfig:
    """Read optional internal Dell connector URLs from env (never exposes raw tokens)."""
    token = (
        os.getenv("DELL_ENTERPRISE_TOKEN")
        or os.getenv("JIRA_API_TOKEN")
        or os.getenv("ADO_PAT")
        or ""
    ).strip()
    return DellEnterpriseConfig(
        jira_url=(os.getenv("DELL_JIRA_URL") or "").strip().rstrip("/"),
        ado_url=(os.getenv("DELL_ADO_URL") or "").strip().rstrip("/"),
        confluence_url=(os.getenv("DELL_CONFLUENCE_URL") or "").strip().rstrip("/"),
        artifactory_url=(os.getenv("DELL_ARTIFACTORY_URL") or "").strip().rstrip("/"),
        has_auth_token=bool(token),
    )


class PlaybookRetriever:
    """Ranks Markdown sections from shared + product notes by keyword overlap (no vector DB)."""

    name = "playbook"

    def __init__(self, notes_map: dict[str, str]) -> None:
        self.notes_map = notes_map

    def retrieve(self, *, query: str, limit: int = 6) -> list[ContextSnippet]:
        terms = extract_query_terms(query)
        ranked: list[ContextSnippet] = []
        for source, body in self.notes_map.items():
            filename = Path(source).name.lower()
            mandatory = any(name in filename for name in _ALWAYS_INCLUDE_FILES)
            for idx, chunk in enumerate(_split_markdown_sections(body), start=1):
                title = chunk.splitlines()[0].lstrip("# ").strip() or f"section-{idx}"
                score = _keyword_score(chunk, terms)
                if mandatory:
                    score += 10.0
                if score > 0 or mandatory:
                    ranked.append(
                        ContextSnippet(
                            source=source,
                            category="playbook",
                            title=title[:80],
                            content=chunk[:1500],
                            score=round(score, 3),
                        )
                    )
        ranked.sort(key=lambda s: (-s.score, s.source))
        return ranked[:limit]


class FeedbackHistoryRetriever:
    """Pulls recent QA Lead verdicts and related failed runs so specialists learn from history."""

    name = "feedback_history"

    def __init__(self, store: RunLogStore | None) -> None:
        self.store = store

    def retrieve(self, *, query: str, limit: int = 3) -> list[ContextSnippet]:
        if self.store is None:
            return []
        terms = extract_query_terms(query)
        snippets: list[ContextSnippet] = []

        for fb in self.store.list_feedback()[:10]:
            text = f"{fb.test_id} verdict={fb.verdict.value} by={fb.recorded_by} notes={fb.notes}"
            score = 2.0 + _keyword_score(text, terms)
            snippets.append(
                ContextSnippet(
                    source=f"runlog:feedback/{fb.run_id}",
                    category="feedback",
                    title=f"QA verdict: {fb.verdict.value}",
                    content=text,
                    score=round(score, 3),
                )
            )

        for run in self.store.list_runs(limit=10):
            if run.status.value != "failed" or not run.error:
                continue
            text = f"ref={run.repo_ref} error={run.error[:240]}"
            score = _keyword_score(text, terms)
            if score > 0:
                snippets.append(
                    ContextSnippet(
                        source=f"runlog:runs/{run.run_id}",
                        category="history",
                        title=f"Past failure ({run.repo_ref})",
                        content=text,
                        score=round(score, 3),
                    )
                )

        snippets.sort(key=lambda s: (-s.score, s.source))
        return snippets[:limit]


class DellEnterpriseRetriever:
    """Configurable read-only stub for Dell Jira/ADO/Confluence/Artifactory context."""

    name = "dell_enterprise"

    def __init__(self, config: DellEnterpriseConfig | None = None) -> None:
        self.config = config or get_enterprise_config()

    def retrieve(self, *, query: str, limit: int = 2) -> list[ContextSnippet]:
        del query, limit
        active = self.config.active_connectors()
        if not active:
            return []
        # Concrete network calls live behind org-approved auth inside Dell's VPN/network.
        return [
            ContextSnippet(
                source=f"enterprise:{connector}",
                category="enterprise",
                title=f"Connector configured ({connector})",
                content=(
                    f"Enterprise connector '{connector}' is configured "
                    f"(auth_token_set={self.config.has_auth_token}). "
                    "Attach org-specific read-only HTTP client adapter to query live records."
                ),
                score=1.0,
            )
            for connector in active
        ]


def retrieve_context_bundle(
    *,
    query: str,
    notes_map: dict[str, str],
    store: RunLogStore | None = None,
    max_chars: int = 6000,
    extra_retrievers: list[ContextRetriever] | None = None,
    enterprise_config: DellEnterpriseConfig | None = None,
) -> ContextBundle:
    """Assemble a ranked, character-budgeted context bundle from all active retrievers."""
    ent_cfg = enterprise_config or get_enterprise_config()
    retrievers: list[ContextRetriever] = [
        PlaybookRetriever(notes_map),
        FeedbackHistoryRetriever(store),
        DellEnterpriseRetriever(ent_cfg),
        *(extra_retrievers or []),
    ]
    all_snippets: list[ContextSnippet] = []
    for retriever in retrievers:
        all_snippets.extend(retriever.retrieve(query=query, limit=6))

    all_snippets.sort(key=lambda s: (-s.score, s.category, s.source))

    selected: list[ContextSnippet] = []
    used_chars = 0
    dropped = 0
    for snippet in all_snippets:
        cost = len(snippet.content) + len(snippet.source) + 32
        if used_chars + cost > max_chars and selected:
            dropped += 1
            continue
        selected.append(snippet)
        used_chars += cost

    return ContextBundle(
        query_terms=sorted(extract_query_terms(query))[:20],
        snippets=selected,
        dropped_count=dropped,
        connectors_active=ent_cfg.active_connectors(),
    )


def extract_query_terms(text: str) -> set[str]:
    """Extract lowercase alphanumeric tokens useful for deterministic relevance ranking."""
    stop = {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "none",
        "true",
        "false",
        "diff",
        "git",
        "const",
        "return",
        "def",
        "class",
    }
    return {
        tok.lower()
        for tok in _TOKEN_RE.findall(text)
        if tok.lower() not in stop and len(tok) >= 3
    }


def _split_markdown_sections(body: str) -> list[str]:
    parts = [p.strip() for p in _SECTION_RE.split(body.strip()) if p.strip()]
    return parts or ([body.strip()] if body.strip() else [])


def _keyword_score(text: str, terms: set[str]) -> float:
    if not terms:
        return 0.0
    lower = text.lower()
    hits = sum(1 for term in terms if term in lower)
    return float(hits)


def describe_enterprise_readiness() -> dict[str, Any]:
    """Summarize active context retrievers and Dell enterprise connectors (no secrets)."""
    cfg = get_enterprise_config()
    return {
        "playbook_retriever": "active",
        "feedback_history_retriever": "active",
        "dell_connectors": {
            "jira": bool(cfg.jira_url),
            "ado": bool(cfg.ado_url),
            "confluence": bool(cfg.confluence_url),
            "artifactory": bool(cfg.artifactory_url),
            "auth_token_configured": cfg.has_auth_token,
        },
    }
