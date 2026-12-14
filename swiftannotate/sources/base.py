from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Generic, TypeVar

from pydantic import ValidationError

from swiftannotate.components import ComponentSpec
from swiftannotate.types import Item, JsonDict

ItemT_co = TypeVar("ItemT_co", bound=Item, covariant=True)


@dataclass(frozen=True)
class Row:
    """One item as JSON text or a decoded object, and where it came from, like `data.jsonl:12`."""

    location: str
    data: str | bytes | JsonDict


class ItemSource(ABC, Generic[ItemT_co]):
    """Items validated as `item_type` from the rows a subclass reads in `_rows`."""

    item_type: type[ItemT_co]

    async def __aiter__(self) -> AsyncIterator[ItemT_co]:
        async for row in self._rows():
            try:
                item = (
                    self.item_type.model_validate(row.data)
                    if isinstance(row.data, dict)
                    else self.item_type.model_validate_json(row.data)
                )
            except ValidationError as error:
                raise ValueError(f"{row.location}: {error}") from error
            yield item

    @abstractmethod
    def _rows(self) -> AsyncIterator[Row]:
        """Read the rows in order, once per pass."""

    @abstractmethod
    def spec(self) -> ComponentSpec: ...
