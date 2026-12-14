import asyncio
import json
from collections.abc import AsyncIterator, Iterable, Sequence
from typing import TypeVar

from pydantic import BaseModel, JsonValue

from swiftannotate.annotators import Annotator
from swiftannotate.backends.base import Backend
from swiftannotate.components import ComponentSpec, RunContext, spec_of
from swiftannotate.connectors import RetryPolicy
from swiftannotate.labeler import LabelRecord
from swiftannotate.stores.base import RecordStore, StoreHeader
from swiftannotate.types import Item, Message, Output, Usage

ItemT = TypeVar("ItemT", bound=Item)
LabelT = TypeVar("LabelT", bound=BaseModel)

NO_DELAY = RetryPolicy(base_delay=0.0)


class ScriptedBackend(Backend):
    """Backend that replays scripted replies in order and repeats the last; strings are raw text."""

    def __init__(
        self,
        replies: Sequence[JsonValue],
        *,
        latency: float = 0.0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        retry: RetryPolicy = NO_DELAY,
    ) -> None:
        if not replies:
            raise ValueError("ScriptedBackend needs at least one reply")
        super().__init__(retry=retry)
        self.replies = list(replies)
        self.latency = float(latency)
        self.usage_per_call = Usage(input_tokens=input_tokens, output_tokens=output_tokens)
        self.calls: list[list[Message]] = []

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        self.calls.append(list(messages))
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if self.latency:
            await asyncio.sleep(self.latency)
        return Output(reply if isinstance(reply, str) else json.dumps(reply), self.usage_per_call)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            replies=self.replies,
            input_tokens=self.usage_per_call.input_tokens,
            output_tokens=self.usage_per_call.output_tokens,
            runtime={"latency": self.latency, "retry": self.retry},
        )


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
