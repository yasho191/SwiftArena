import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Iterable, Sized
from dataclasses import dataclass, field
from typing import Any, TypeVar

from tqdm import tqdm

from swiftarena.annotate.labeler import Failed, Labeler, input_digest
from swiftarena.annotate.stores.base import RecordStore
from swiftarena.sources.base import ItemSource
from swiftarena.types import Item, Usage

ItemT = TypeVar("ItemT", bound=Item)

logger = logging.getLogger("swiftarena")


@dataclass
class RunSummary:
    """What one run wrote, by status, plus the items it skipped and the tokens it spent."""

    counts: Counter[str] = field(default_factory=Counter)
    skipped: int = 0
    usage: Usage = field(default_factory=Usage)


async def label_dataset(
    labeler: Labeler[ItemT, Any],
    items: ItemSource[ItemT] | Iterable[ItemT],
    store: RecordStore,
    *,
    concurrency: int = 8,
    progress: bool = True,
    retry_all_failed: bool = False,
) -> RunSummary:
    """Label every item that has no record yet, or whose latest failure a rerun can change."""
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    await store.open(labeler.fingerprint, labeler.spec())
    try:
        finished = await _finished(store, retry_all_failed)
        return await _label_new_items(labeler, items, store, finished, concurrency, progress)
    finally:
        await store.close()


async def _label_new_items(
    labeler: Labeler[ItemT, Any],
    items: ItemSource[ItemT] | Iterable[ItemT],
    store: RecordStore,
    finished: dict[str, str | None],
    concurrency: int,
    progress: bool,
) -> RunSummary:
    seen: set[str] = set()
    summary = RunSummary()
    slots = asyncio.Semaphore(concurrency)
    total = len(items) if isinstance(items, Sized) else None
    with tqdm(total=total, unit="item", disable=not progress) as bar:

        async def label(item: ItemT) -> None:
            try:
                record = await labeler.label(item)
                await store.append(record)
                summary.counts[record.status] += 1
                summary.usage += record.usage
                bar.update()
            finally:
                slots.release()

        stream = items if isinstance(items, ItemSource) else _each(items)
        async with asyncio.TaskGroup() as group:
            async for item in stream:
                duplicate = item.id in seen
                seen.add(item.id)
                if duplicate:
                    logger.warning("skipped duplicate item id %r", item.id)
                if duplicate or _is_finished(item, finished):
                    summary.skipped += 1
                    bar.update()
                    continue
                await slots.acquire()
                group.create_task(label(item))
    return summary


def label_dataset_sync(
    labeler: Labeler[ItemT, Any],
    items: ItemSource[ItemT] | Iterable[ItemT],
    store: RecordStore,
    *,
    concurrency: int = 8,
    progress: bool = True,
    retry_all_failed: bool = False,
) -> RunSummary:
    """`label_dataset` for code that has no event loop."""
    return asyncio.run(
        label_dataset(
            labeler,
            items,
            store,
            concurrency=concurrency,
            progress=progress,
            retry_all_failed=retry_all_failed,
        )
    )


async def _each(items: Iterable[ItemT]) -> AsyncIterator[ItemT]:
    for item in items:
        yield item


async def _finished(store: RecordStore, retry_all_failed: bool) -> dict[str, str | None]:
    """Each id a resume skips, mapped to None if labeled, or to the input its failure holds for."""
    finished: dict[str, str | None] = {}
    async for record in store.existing():
        if not isinstance(record, Failed):
            finished[record.item_id] = None
        elif record.input_digest is not None and not retry_all_failed:
            finished[record.item_id] = record.input_digest
        else:
            finished.pop(record.item_id, None)
    return finished


def _is_finished(item: Item, finished: dict[str, str | None]) -> bool:
    if item.id not in finished:
        return False
    digest = finished[item.id]
    return digest is None or digest == input_digest(item)
