"""The rules that keep the service modular: the logic loads no I/O library, and the adapters
import no other adapter, no service and no wiring."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "lead_radar"
LOGIC = (
    "contracts", "signals", "qualify", "quotes", "quote_causes", "letters", "review", "osm",
    "labels", "agreement", "lessons", "migrations",
)  # fmt: skip
ADAPTERS = ("website", "llm", "store", "learning_store", "osm_extract")
IO_LIBRARIES = {
    "httpx", "openai", "sqlite3", "fastapi", "uvicorn", "starlette", "socket", "osmium"
}  # fmt: skip


def imports_of(module: str) -> set[str]:
    tree = ast.parse((PACKAGE / f"{module}.py").read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_the_logic_loads_no_io_library() -> None:
    modules = ", ".join(f"lead_radar.{name}" for name in LOGIC)
    probe = (
        f"import sys, {modules}; "
        f"print(sorted({{m.split('.')[0] for m in sys.modules}} & {IO_LIBRARIES!r}))"
    )
    # the probe is built from this file's constants, not from outside input
    loaded = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert loaded.stdout.strip() == "[]"


@pytest.mark.parametrize("module", LOGIC)
def test_the_logic_imports_only_logic(module: str) -> None:
    ours = {name for name in imports_of(module) if name.startswith("lead_radar")}
    assert ours <= {f"lead_radar.{name}" for name in LOGIC}


@pytest.mark.parametrize("module", ADAPTERS)
def test_adapters_stay_independent(module: str) -> None:
    ours = {name for name in imports_of(module) if name.startswith("lead_radar")}
    allowed = {f"lead_radar.{name}" for name in LOGIC}
    assert ours <= allowed, ours
