"""Loader for external versioned Markdown prompts under prompts/<agent>/<version>.md."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)
_SECTION_RE = re.compile(r"^##\s+(SYSTEM|USER)\s*$", re.MULTILINE)


class PromptTemplate(BaseModel):
    """Parsed versioned prompt loaded from disk (never hardcoded inside runner logic)."""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1)
    version: str = Field(min_length=1)
    tier: str = Field(default="strong", min_length=1)
    system_prompt: str = Field(min_length=1)
    user_template: str = Field(min_length=1)
    source_path: str = Field(min_length=1)


def list_prompt_versions(agent_name: str, prompts_dir: str | Path = "prompts") -> list[str]:
    """Return sorted version identifiers available for an agent (e.g. ['v1', 'v2'])."""
    folder = Path(prompts_dir) / agent_name
    if not folder.is_dir():
        return []
    return sorted((p.stem for p in folder.glob("*.md") if p.is_file()), key=_version_sort_key)


def load_prompt(
    agent_name: str,
    *,
    version: str = "latest",
    prompts_dir: str | Path = "prompts",
) -> PromptTemplate:
    """Load a versioned Markdown prompt for agent_name ('latest' picks highest version)."""
    available = list_prompt_versions(agent_name, prompts_dir=prompts_dir)
    if not available:
        raise FileNotFoundError(f"No prompt files found under {Path(prompts_dir) / agent_name}")

    chosen = available[-1] if version == "latest" else version
    if chosen not in available:
        raise FileNotFoundError(
            f"Prompt version '{chosen}' not found for '{agent_name}'. Available: {available}"
        )

    path = Path(prompts_dir) / agent_name / f"{chosen}.md"
    raw = path.read_text(encoding="utf-8")
    meta, body = _split_frontmatter(raw)
    system_prompt, user_template = _split_sections(body, path)

    return PromptTemplate(
        agent=str(meta.get("agent") or agent_name),
        version=str(meta.get("version") or chosen),
        tier=str(meta.get("tier") or "strong"),
        system_prompt=system_prompt,
        user_template=user_template,
        source_path=path.as_posix(),
    )


def list_all_prompts(prompts_dir: str | Path = "prompts") -> dict[str, list[str]]:
    """Return {agent_name: [versions...]} for UI dropdowns and eval tracking."""
    base = Path(prompts_dir)
    if not base.is_dir():
        return {}
    return {
        child.name: list_prompt_versions(child.name, prompts_dir=base)
        for child in sorted(base.iterdir())
        if child.is_dir()
    }


def _split_frontmatter(raw: str) -> tuple[dict[str, object], str]:
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw
    parsed = yaml.safe_load(match.group(1)) or {}
    if not isinstance(parsed, dict):
        return {}, match.group(2)
    return parsed, match.group(2)


def _split_sections(body: str, path: Path) -> tuple[str, str]:
    matches = list(_SECTION_RE.finditer(body))
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        name = match.group(1).upper()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        sections[name] = body[start:end].strip()
    if "SYSTEM" not in sections or "USER" not in sections:
        raise ValueError(f"Prompt file {path} must define '## SYSTEM' and '## USER' sections.")
    return sections["SYSTEM"], sections["USER"]


def _version_sort_key(stem: str) -> tuple[int, str]:
    digits = re.sub(r"\D", "", stem)
    return (int(digits) if digits else 0, stem)
