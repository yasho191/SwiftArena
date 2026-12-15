import ast
import subprocess
import sys
from pathlib import Path

import swiftarena

PACKAGE = Path(swiftarena.__file__).parent
CORE_FILES = sorted(
    path for path in PACKAGE.rglob("*.py") if PACKAGE / "annotate" not in path.parents
)
CORE_MODULES = [
    ".".join(path.relative_to(PACKAGE.parent).with_suffix("").parts).removesuffix(".__init__")
    for path in CORE_FILES
]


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


def is_annotate(module: str) -> bool:
    return module == "swiftarena.annotate" or module.startswith("swiftarena.annotate.")


def test_no_core_file_imports_annotate() -> None:
    offenders = {
        str(path.relative_to(PACKAGE.parent)): sorted(filter(is_annotate, imports_of(path)))
        for path in CORE_FILES
    }

    assert {path: modules for path, modules in offenders.items() if modules} == {}


def test_importing_every_core_module_loads_no_annotate_module() -> None:
    script = (
        "import importlib, sys\n"
        f"for module in {CORE_MODULES!r}:\n"
        "    importlib.import_module(module)\n"
        "print(sorted(m for m in sys.modules if m.split('.')[:2] == ['swiftarena', 'annotate']))"
    )

    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout

    assert loaded.strip() == "[]"
