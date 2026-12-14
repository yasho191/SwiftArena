import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from swiftannotate.sources import JsonlSource
from swiftannotate.testing.contracts import SourceContract
from swiftannotate.testing.contracts.source import MakeSource, items_of
from swiftannotate.types import Item, JsonDict, PromptResponse


class TestJsonlSource(SourceContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> MakeSource:
        def make(rows: Sequence[JsonDict]) -> JsonlSource[PromptResponse]:
            path = tmp_path / "items.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            return JsonlSource(path, PromptResponse)

        return make


async def test_blank_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text('{"id": "a"}\n\n{"id": "b"}\n')

    assert await items_of(JsonlSource(path, Item)) == [Item(id="a"), Item(id="b")]


async def test_the_error_names_the_bad_line(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text('{"id": "a"}\n{"name": "no id"}\n')

    with pytest.raises(ValueError, match=r"items\.jsonl:2"):
        await items_of(JsonlSource(path, Item))
