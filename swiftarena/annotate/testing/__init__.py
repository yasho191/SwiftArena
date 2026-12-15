from collections.abc import AsyncIterator, Iterable
from typing import TypeVar

from pydantic import BaseModel

from swiftarena.annotate.annotators import Annotator, RunContext
from swiftarena.annotate.labeler import LabelRecord
from swiftarena.annotate.stores.base import RecordStore, StoreHeader
from swiftarena.components import ComponentSpec, spec_of
from swiftarena.types import Item

ItemT = TypeVar("ItemT", bound=Item)
LabelT = TypeVar("LabelT", bound=BaseModel)


class MemoryStore(RecordStore):
    """A record store in memory; reopen it by opening the same object again."""

    def __init__(self) -> None:
        self.header: StoreHeader | None = None
        self.records: list[LabelRecord] = []

    def spec(self) -> ComponentSpec:
        return spec_of(self)

    async def _claim(self, header: StoreHeader) -> StoreHeader:
        if self.header is None:
            self.header = header
        return self.header

    async def _records(self) -> AsyncIterator[LabelRecord]:
        for record in list(self.records):
            yield record

    async def _append(self, record: LabelRecord) -> None:
        self.records.append(record)


async def assert_deterministic(judge: Annotator[ItemT, LabelT], items: Iterable[ItemT]) -> None:
    """Annotate every item twice and fail if any label differs."""
    differing = []
    for item in items:
        first = await judge.annotate(item, RunContext(item.id))
        second = await judge.annotate(item, RunContext(item.id))
        if first.value != second.value:
            differing.append(item.id)
    if differing:
        raise AssertionError(f"{type(judge).__name__} changed its label for items {differing}")
