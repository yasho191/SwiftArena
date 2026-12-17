import ast
import subprocess
import sys
from pathlib import Path

import pytest

import swiftarena

PACKAGE = Path(swiftarena.__file__).parent
# The core: specs, connector families, sandboxes, and serving. It imports nothing above it.
CORE = {
    "__init__",
    "_version",
    "components",
    "connectors",
    "errors",
    "types",
    "sandboxes",
    "serving",
    "testing",
}
# The entrypoints: the API and the command line. Nothing imports them.
ENTRYPOINTS = {"api", "cli"}
# The packages between, by rank: each imports only packages of a lower rank.
RANKS = {
    "records": 0,
    "artifacts": 1,
    "researchers": 2,
    "targets": 2,
    "evaluators": 3,
    "campaigns": 4,
    "experiments": 5,
    "executors": 6,
    "worker": 7,
}


def top(path: Path) -> str:
    return path.relative_to(PACKAGE).parts[0].removesuffix(".py")


FILES = sorted(path for path in PACKAGE.rglob("*.py") if "__pycache__" not in path.parts)


def files_in(names: set[str]) -> list[Path]:
    return [path for path in FILES if top(path) in names]


def module_of(path: Path) -> str:
    parts = path.relative_to(PACKAGE.parent).with_suffix("").parts
    return ".".join(parts).removesuffix(".__init__")


def imports_of(path: Path) -> set[str]:
    """Every module a file imports, at any level, including under `TYPE_CHECKING`."""
    imported: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def package_of(module: str) -> str | None:
    parts = module.split(".")
    return parts[1] if parts[0] == "swiftarena" and len(parts) > 1 else None


def test_every_top_level_module_has_a_layer() -> None:
    names = {top(path) for path in FILES}

    assert sorted(names - CORE - ENTRYPOINTS - RANKS.keys()) == []


def test_the_core_imports_nothing_above_it() -> None:
    upper = ENTRYPOINTS | RANKS.keys()
    offenders = {
        module_of(path): sorted(m for m in imports_of(path) if package_of(m) in upper)
        for path in files_in(CORE)
    }

    assert {module: found for module, found in offenders.items() if found} == {}


def test_each_package_imports_only_packages_ranked_below_it() -> None:
    offenders = {}
    for path in files_in(set(RANKS)):
        own = top(path)
        bad = sorted(
            module
            for module in imports_of(path)
            if (other := package_of(module)) is not None
            and other != own
            and (other in ENTRYPOINTS or RANKS.get(other, -1) >= RANKS[own])
        )
        if bad:
            offenders[module_of(path)] = bad

    assert offenders == {}


@pytest.mark.parametrize("layer", ["core", "packages"], ids=["core", "packages-below-entrypoints"])
def test_importing_a_layer_loads_nothing_above_it(layer: str) -> None:
    lower, upper = (
        (CORE, ENTRYPOINTS | RANKS.keys()) if layer == "core" else (set(RANKS), ENTRYPOINTS)
    )
    modules = [module_of(path) for path in files_in(lower)]
    above = sorted(f"swiftarena.{name}" for name in upper)
    script = (
        "import importlib, sys\n"
        f"for module in {modules!r}:\n"
        "    importlib.import_module(module)\n"
        f"above = {above!r}\n"
        "print(sorted(m for m in sys.modules if '.'.join(m.split('.')[:2]) in above))"
    )

    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout

    assert loaded.strip() == "[]"
