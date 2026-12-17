import ast
import subprocess
import sys
from pathlib import Path

import pytest

import swiftarena

PACKAGE = Path(swiftarena.__file__).parent
LAYERS = {"harness": PACKAGE / "harness", "api": PACKAGE / "api"}
# Each layer may import the layers before it, and never one after it.
ABOVE = {"core": ("harness", "api"), "harness": ("api",)}


def files_of(layer: str) -> list[Path]:
    if layer != "core":
        return sorted(LAYERS[layer].rglob("*.py"))
    upper = LAYERS.values()
    return sorted(
        path for path in PACKAGE.rglob("*.py") if not any(d in path.parents for d in upper)
    )


def module_of(path: Path) -> str:
    return ".".join(path.relative_to(PACKAGE.parent).with_suffix("").parts).removesuffix(
        ".__init__"
    )


def imports_of(path: Path) -> set[str]:
    """Every module a file imports, at any level, including under `TYPE_CHECKING`."""
    imported: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    return imported


def is_in(module: str, layer: str) -> bool:
    return module == f"swiftarena.{layer}" or module.startswith(f"swiftarena.{layer}.")


@pytest.mark.parametrize("layer", sorted(ABOVE))
def test_no_file_imports_a_layer_above_its_own(layer: str) -> None:
    offenders = {
        str(path.relative_to(PACKAGE.parent)): sorted(
            module for module in imports_of(path) if any(is_in(module, up) for up in ABOVE[layer])
        )
        for path in files_of(layer)
    }

    assert {path: modules for path, modules in offenders.items() if modules} == {}


@pytest.mark.parametrize("layer", sorted(ABOVE))
def test_importing_every_module_of_a_layer_loads_nothing_above_it(layer: str) -> None:
    modules = [module_of(path) for path in files_of(layer)]
    upper = [["swiftarena", up] for up in ABOVE[layer]]
    script = (
        "import importlib, sys\n"
        f"for module in {modules!r}:\n"
        "    importlib.import_module(module)\n"
        f"upper = {upper!r}\n"
        "print(sorted(m for m in sys.modules if m.split('.')[:2] in upper))"
    )

    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout

    assert loaded.strip() == "[]"
