"""Check the code rules that ruff, mypy, and import-linter can't express; exit 1 on a breach.

1. Every top-level module of `swiftarena` is in one of the layers in `pyproject.toml`, so a new
   package can't dodge the import rules by being left out of them.
2. Importing a layer loads nothing above it, including modules a registry loads by name.
3. A package keeps its public pydantic models in its `records.py`, and the API keeps its own
   under `swiftarena/api/models/`, so a reader knows where a package's data is defined. A module
   that is a layer by itself, such as `worker.py`, holds its own models. Names starting with `_`
   are a module's private parsing helpers, and may live anywhere.
"""

import importlib
import inspect
import pkgutil
import subprocess
import sys
import tomllib
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "swiftarena"
# Where a package's models live, when it isn't its records.py.
MODEL_HOMES = {"api": "swiftarena.api.models"}


def layers() -> list[list[str]]:
    """The layers in `pyproject.toml`, highest first, each a list of top-level names."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    (contract,) = (c for c in config["tool"]["importlinter"]["contracts"] if c["type"] == "layers")
    return [
        [name.strip() for name in layer.replace("|", ":").split(":")]
        for layer in contract["layers"]
    ]


def top_level() -> set[str]:
    return {info.name for info in pkgutil.iter_modules([str(ROOT / PACKAGE)])}


def modules_of(name: str) -> list[str]:
    module = importlib.import_module(f"{PACKAGE}.{name}")
    found = [module.__name__]
    if hasattr(module, "__path__"):
        found += [
            info.name for info in pkgutil.walk_packages(module.__path__, f"{module.__name__}.")
        ]
    return found


def unlayered() -> list[str]:
    layered = {name for layer in layers() for name in layer}
    return [
        f"swiftarena.{name} is in no layer; add it to [tool.importlinter] in pyproject.toml"
        for name in sorted(top_level() - layered)
    ]


def loads_above() -> list[str]:
    stack = layers()
    # The package itself sits below every layer: `import swiftarena` loads only the bottom one.
    checks = [([PACKAGE], "swiftarena itself", stack[:-1])] + [
        ([module for name in layer for module in modules_of(name)], " : ".join(layer), stack[:i])
        for i, layer in enumerate(stack)
    ]
    problems = []
    for modules, label, upper_layers in checks:
        above = sorted(f"{PACKAGE}.{name}" for upper in upper_layers for name in upper)
        if not above:
            continue
        script = (
            "import importlib, sys\n"
            f"for module in {modules!r}:\n"
            "    importlib.import_module(module)\n"
            f"above = {above!r}\n"
            "print('\\n'.join(sorted(m for m in sys.modules\n"
            "    if any(m == a or m.startswith(a + '.') for a in above))))"
        )
        run = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        if run.returncode != 0:
            last = run.stderr.strip().splitlines()[-1:] or ["no output"]
            problems.append(f"importing {label} fails: {last[0]}")
            continue
        loaded = run.stdout.split()
        problems += [f"importing {label} loads {module}, which is above it" for module in loaded]
    return problems


def misplaced_models() -> list[str]:
    problems = []
    for name in sorted(top_level()):
        if not (ROOT / PACKAGE / name).is_dir():
            continue
        home = MODEL_HOMES.get(name, f"{PACKAGE}.{name}.records")
        for module_name in modules_of(name):
            if module_name == home or module_name.startswith(home + "."):
                continue
            module = importlib.import_module(module_name)
            for attribute, value in vars(module).items():
                if (
                    inspect.isclass(value)
                    and issubclass(value, BaseModel)
                    and value.__module__ == module_name
                    and not attribute.startswith("_")
                ):
                    problems.append(f"{module_name}.{attribute} is a model; define it in {home}")
    return problems


def main() -> int:
    try:
        problems = unlayered() or loads_above() + misplaced_models()
    except ImportError as error:
        problems = [f"swiftarena doesn't import: {error}"]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print("code rules: every module is layered, and every model is in its package's records")
    return 0


if __name__ == "__main__":
    sys.exit(main())
