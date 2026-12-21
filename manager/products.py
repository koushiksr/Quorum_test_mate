"""Dynamic multi-product profiles so one Testmate instance serves many products."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ProductProfile(BaseModel):
    """Product-specific configuration loaded from products/<product_id>/profile.yaml."""

    model_config = ConfigDict(extra="forbid")

    product_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    description: str = ""
    product_type: Literal["desktop", "web", "api", "hybrid"] = "hybrid"
    test_stack: list[str] = Field(default_factory=lambda: ["pytest"])
    repo_ref: str = "HEAD"
    repo_url: str = ""
    tests_repo_url: str = ""
    jenkins_job: str = "testmate"
    jenkins_agent_label: str = "windows-clean"
    base_url_env: str = "APP_BASE_URL"
    branch_prefix: str = "testmate"
    require_human_approval: bool = False
    owner_team: str = "qa-platform"
    notes_dir: str | None = None

    def summary(self) -> str:
        """Compact summary injected into agent prompts."""
        stack = ", ".join(self.test_stack)
        return (
            f"{self.display_name} (id={self.product_id}, type={self.product_type}, "
            f"stack=[{stack}], base_env={self.base_url_env}, owner={self.owner_team})"
        )


def list_products(products_dir: str | Path = "products") -> list[ProductProfile]:
    """Load all valid product profiles sorted by display name."""
    base = Path(products_dir)
    if not base.is_dir():
        return []
    profiles: list[ProductProfile] = []
    for profile_path in sorted(base.glob("*/profile.yaml")):
        profiles.append(_load_profile_file(profile_path))
    return sorted(profiles, key=lambda p: p.display_name.lower())


def load_product(product_id: str, products_dir: str | Path = "products") -> ProductProfile:
    """Load one product profile by product_id."""
    profile_path = Path(products_dir) / product_id / "profile.yaml"
    if not profile_path.is_file():
        available = [p.product_id for p in list_products(products_dir)]
        raise FileNotFoundError(
            f"Product profile '{product_id}' not found. Available: {available}"
        )
    return _load_profile_file(profile_path)


def build_custom_product(
    *,
    display_name: str,
    product_type: Literal["desktop", "web", "api", "hybrid"] = "hybrid",
    repo_ref: str = "HEAD",
    jenkins_job: str = "testmate",
    base_url_env: str = "APP_BASE_URL",
    require_human_approval: bool = False,
) -> ProductProfile:
    """Build an ad-hoc ProductProfile from UI form inputs."""
    slug = (
        "".join(ch.lower() if ch.isalnum() else "_" for ch in display_name).strip("_") or "custom"
    )
    stack_map = {
        "desktop": ["pytest", "pywinauto"],
        "web": ["pytest", "selenium"],
        "api": ["pytest", "requests"],
        "hybrid": ["pytest", "pywinauto", "selenium", "requests"],
    }
    return ProductProfile(
        product_id=slug,
        display_name=display_name,
        description="Custom product run submitted dynamically.",
        product_type=product_type,
        test_stack=stack_map[product_type],
        repo_ref=repo_ref,
        jenkins_job=jenkins_job,
        base_url_env=base_url_env,
        require_human_approval=require_human_approval,
        notes_dir="notes",
    )


def merge_product_notes(
    product: ProductProfile | None,
    *,
    shared_notes_dir: str | Path = "notes",
) -> dict[str, str]:
    """Load shared repo notes plus product-specific notes (product notes override same names)."""
    merged: dict[str, str] = {}
    product_folder = Path(product.notes_dir) if product and product.notes_dir else None
    for folder in (Path(shared_notes_dir), product_folder):
        if folder is None or not folder.is_dir():
            continue
        for md_file in sorted(folder.glob("*.md")):
            if md_file.is_file():
                label = f"{folder.as_posix()}/{md_file.name}"
                merged[label] = md_file.read_text(encoding="utf-8")
    return merged


def _load_profile_file(path: Path) -> ProductProfile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid product profile YAML in {path}")
    product_notes = path.parent / "notes"
    if not raw.get("notes_dir") and product_notes.is_dir():
        raw["notes_dir"] = product_notes.as_posix()
    return ProductProfile.model_validate(raw)
