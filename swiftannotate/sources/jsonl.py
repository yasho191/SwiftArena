from collections.abc import AsyncIterator
from pathlib import Path
from typing import TypeVar

from swiftannotate.components import ComponentSpec, spec_of
from swiftannotate.sources.base import ItemSource, Row
from swiftannotate.types import Item

ItemT = TypeVar("ItemT", bound=Item)


class JsonlSource(ItemSource[ItemT]):
    """Items read lazily from a JSON Lines file, one item per line."""

    def __init__(self, path: str | Path, item_type: type[ItemT]) -> None:
        self.path = Path(path)
        self.item_type = item_type

    async def _rows(self) -> AsyncIterator[Row]:
        with self.path.open(encoding="utf-8") as lines:
            for number, line in enumerate(lines, start=1):
                if line.strip():
                    yield Row(f"{self.path}:{number}", line)

    def spec(self) -> ComponentSpec:
        return spec_of(self, path=str(self.path), item_type=self.item_type)
