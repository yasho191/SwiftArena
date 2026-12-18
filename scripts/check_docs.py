"""Fail when design.md names something the code doesn't have and the text doesn't mark as planned.

A backticked span outside code fences is checked when it is a name: an identifier or dotted
path, optionally called or used as a decorator, whose first part is capitalized, is
`swiftarena`, or follows an `@`. Lowercase names are parameters, fields, or methods as often
as functions, so they are not checked. File names such as `README.md` are not names.

A checked name exists when its first part is in `swiftarena.__all__`, is a public attribute of
a `swiftarena` module or of a test helper in `tests/contracts/` or `tests/fakes/`, is a
builtin, or is the key variable of a serving engine, and each later part is an attribute or
field of the part before it.

A name that doesn't exist passes only when its line, or the nearest heading above it, names a
step of the harness roadmap, such as "H.1".

Run it from the repository root: `python scripts/check_docs.py`.
"""

import builtins
import dataclasses
import importlib
import pkgutil
import re
import sys
from pathlib import Path

from pydantic import BaseModel

import swiftarena
from swiftarena.serving.compose import ENGINES

ROOT = Path(__file__).parent.parent
# The contract suites and fakes the docs describe live in the tests, as top-level packages.
TEST_HELPERS = ("contracts", "fakes")
DESIGN = ROOT / "docs" / "src" / "design.md"
SPAN = re.compile(r"`([^`]+)`")
NAME = re.compile(r"@?(?P<path>[A-Za-z_]\w*(?:\.\w+)*)(?:\(.*\))?")
FILE = re.compile(r"\.(md|py|jsonl?|ya?ml|toml)$")
PHASE_MARKER = re.compile(r"\bH\.\d+\b")


def code_names() -> dict[str, object]:
    packages = pkgutil.walk_packages(swiftarena.__path__, "swiftarena.")
    modules = [swiftarena, *(importlib.import_module(info.name) for info in packages)]
    sys.path.insert(0, str(ROOT / "tests"))
    for helper in TEST_HELPERS:
        package = importlib.import_module(helper)
        found = pkgutil.walk_packages(package.__path__, f"{helper}.")
        modules += [importlib.import_module(info.name) for info in found]
    names: dict[str, object] = {name: getattr(builtins, name) for name in dir(builtins)}
    for module in modules:
        names.update({name: value for name, value in vars(module).items() if name[0] != "_"})
    names.update({name: getattr(swiftarena, name) for name in swiftarena.__all__})
    names.update({e.api_key_env: e for e in ENGINES.values() if e.api_key_env})
    names["swiftarena"] = swiftarena
    return names


def has_member(owner: object, name: str) -> bool:
    if hasattr(owner, name):
        return True
    if isinstance(owner, type) and issubclass(owner, BaseModel):
        return name in owner.model_fields
    return dataclasses.is_dataclass(owner) and name in {f.name for f in dataclasses.fields(owner)}


def exists(path: str, names: dict[str, object]) -> bool:
    head, *members = path.split(".")
    if head not in names:
        return False
    owner = names[head]
    for member in members:
        if not has_member(owner, member):
            return False
        owner = getattr(owner, member, None)
    return True


def is_checked(span: str, path: str) -> bool:
    head = path.partition(".")[0]
    return not FILE.search(path) and (
        head[0].isupper() or head == "swiftarena" or span.startswith("@")
    )


def missing_names(text: str, names: dict[str, object]) -> list[str]:
    problems = []
    heading = ""
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("#"):
            heading = line
        if PHASE_MARKER.search(line) or PHASE_MARKER.search(heading):
            continue
        for span in SPAN.findall(line):
            name = NAME.fullmatch(span)
            if name and is_checked(span, name["path"]) and not exists(name["path"], names):
                problems.append(f"{DESIGN.name}:{number}: `{span}` is not in the code")
    return problems


def main() -> int:
    problems = missing_names(DESIGN.read_text(encoding="utf-8"), code_names())
    for problem in problems:
        print(problem)
    if problems:
        print("Rename the name to match the code, or mark it planned, such as (H.1).")
        return 1
    print(f"{DESIGN.name}: every checked name exists in the code or is marked planned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
