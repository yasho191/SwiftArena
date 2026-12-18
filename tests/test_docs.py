import importlib
import re
import sys
import textwrap
import traceback
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest

import swiftarena
import swiftarena.api
import swiftarena.artifacts
import swiftarena.aws
import swiftarena.campaigns
import swiftarena.evaluators
import swiftarena.executors
import swiftarena.experiments
import swiftarena.researchers
import swiftarena.targets

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "docs" / "src"
FENCE = re.compile(r" *```(?P<info>.*)")


class Block(NamedTuple):
    fence_line: int
    source: str


def python_blocks(page: Path) -> list[Block]:
    """The page's ```python blocks; other fences, such as ```pyi interface sketches, don't run."""
    blocks: list[Block] = []
    info: str | None = None
    fence_line = 0
    body: list[str] = []
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), start=1):
        fence = FENCE.fullmatch(line)
        if info is None and fence:
            info, fence_line, body = fence["info"].strip(), number, []
        elif info is not None and fence and not fence["info"].strip():
            if info.partition(" ")[0] == "python":
                blocks.append(Block(fence_line, textwrap.dedent("\n".join(body))))
            info = None
        elif info is not None:
            body.append(line)
    return blocks


@cache
def run_page(page: Path) -> ModuleType:
    """Run a page's python blocks once, in order, as one importable module named after the page."""
    module = ModuleType(f"docs_{page.parent.name}_{page.stem}".lower().replace("-", "_"))
    sys.modules[module.__name__] = module
    for block in python_blocks(page):
        exec(compile("\n" * block.fence_line + block.source, page, "exec"), module.__dict__)
    return module


PAGES = [page for page in [ROOT / "README.md", *sorted(DOCS.rglob("*.md"))] if python_blocks(page)]


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_every_python_block_runs_offline(
    page: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    run_page(page)


def test_sketches_are_skipped_and_errors_name_the_page_line(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text("# Title\n\n```pyi\nundefined\n```\n\n```python\nx = 1\n1 / 0\n```\n")

    with pytest.raises(ZeroDivisionError) as raised:
        run_page(page)

    frame = traceback.extract_tb(raised.tb)[-1]
    assert (frame.filename, frame.lineno) == (str(page), 9)


CONNECTOR_GUIDE = run_page(DOCS / "connectors.md")
TestGuideSandbox = CONNECTOR_GUIDE.TestJobsApiSandbox
TestGuideTarget = CONNECTOR_GUIDE.TestHostedTarget


def documented_names() -> set[str]:
    names: set[str] = set()
    for page in (DOCS / "reference").glob("*.md"):
        for path in re.findall(r"^::: (\S+)$", page.read_text(encoding="utf-8"), re.MULTILINE):
            module = importlib.import_module(path)
            names.update(getattr(module, "__all__", [n for n in vars(module) if n[0] != "_"]))
    return names


def test_every_public_name_is_on_a_reference_page() -> None:
    packages = [
        swiftarena,
        swiftarena.api,
        swiftarena.artifacts,
        swiftarena.aws,
        swiftarena.campaigns,
        swiftarena.evaluators,
        swiftarena.executors,
        swiftarena.experiments,
        swiftarena.researchers,
        swiftarena.targets,
    ]
    public = {name for package in packages for name in package.__all__}
    public -= {"__version__"}

    assert sorted(public - documented_names()) == []
