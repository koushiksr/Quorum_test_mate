"""Read-only loader for Markdown memory notes under notes/."""

from __future__ import annotations

from pathlib import Path


def load_notes(
    notes_dir: str | Path = "notes",
    notes_paths: list[str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Read Markdown notes into a sorted {relative_path: content} dict (read-only)."""
    base = Path(notes_dir)
    if notes_paths:
        selected = [Path(path) if Path(path).is_absolute() else base / path for path in notes_paths]
    elif base.exists():
        selected = sorted(path for path in base.glob("*.md") if path.is_file())
    else:
        return {}, []

    notes: dict[str, str] = {}
    resolved_paths: list[str] = []
    for file_path in selected:
        if not file_path.is_file():
            raise FileNotFoundError(f"Note file not found: {file_path}")
        try:
            key = file_path.relative_to(base).as_posix()
        except ValueError:
            key = file_path.as_posix()
        notes[f"{base.name}/{key}" if not key.startswith(f"{base.name}/") else key] = (
            file_path.read_text(encoding="utf-8")
        )
        resolved_paths.append(str(file_path))

    return notes, resolved_paths
