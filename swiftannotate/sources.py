"""Item sources: any iterable of items that can describe itself as a spec."""

from collections.abc import Iterator
from pathlib import Path
from typing import Generic, Protocol, TypeVar

from pydantic import ValidationError

from swiftannotate.components import ComponentSpec, spec_of
from swiftannotate.types import Item

ItemT = TypeVar("ItemT", bound=Item)
ItemT_co = TypeVar("ItemT_co", bound=Item, covariant=True)


class ItemSource(Protocol[ItemT_co]):
    """Any iterable of items with a spec."""

    def __iter__(self) -> Iterator[ItemT_co]: ...
    def spec(self) -> ComponentSpec: ...


class JsonlSource(Generic[ItemT]):
    """Items read lazily from a JSON Lines file, one item per line."""

    def __init__(self, path: str | Path, item_type: type[ItemT]) -> None:
        self.path = Path(path)
        self.item_type = item_type

    def __iter__(self) -> Iterator[ItemT]:
        with self.path.open(encoding="utf-8") as lines:
            for number, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    yield self.item_type.model_validate_json(line)
                except ValidationError as error:
                    raise ValueError(f"{self.path}:{number}: {error}") from error

    def spec(self) -> ComponentSpec:
        return spec_of(self, path=str(self.path), item_type=self.item_type)
