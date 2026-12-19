"""PEP 517 build wrapper so editable installs copy modules instead of relying on .pth files.

On macOS, dot-directories such as .venv can receive the UF_HIDDEN flag, causing
Python 3.12+ site.py to skip all .pth files inside .venv. Forwarding editable
builds to wheel builds avoids .pth files completely while uv cache-keys keep
local source edits synced automatically.
"""

from hatchling.build import (
    build_sdist,
    build_wheel,
    get_requires_for_build_sdist,
    get_requires_for_build_wheel,
    prepare_metadata_for_build_wheel,
)

build_editable = build_wheel
get_requires_for_build_editable = get_requires_for_build_wheel
prepare_metadata_for_build_editable = prepare_metadata_for_build_wheel

__all__ = [
    "build_editable",
    "build_sdist",
    "build_wheel",
    "get_requires_for_build_editable",
    "get_requires_for_build_sdist",
    "get_requires_for_build_wheel",
    "prepare_metadata_for_build_editable",
    "prepare_metadata_for_build_wheel",
]
