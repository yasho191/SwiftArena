import asyncio
from collections.abc import Callable

import pytest

from swiftarena.annotate.annotators import Score
from swiftarena.annotate.errors import ResumeConflictError
from swiftarena.annotate.labeler import (
    Accepted,
    Attempt,
    Failed,
    LabelRecord,
    Rejected,
    Unvalidated,
)
from swiftarena.annotate.stores.base import RecordStore, StoreHeader
from swiftarena.components import ComponentSpec, build
from swiftarena.types import Usage

OpenStore = Callable[[], RecordStore]

OWNER = ComponentSpec(type="labeler", params={"threshold": 0.5})
OWNER_WITH_NEW_RUNTIME = ComponentSpec(
    type="labeler", params={"threshold": 0.5}, runtime={"timeout": 5.0}
)
OTHER = ComponentSpec(type="labeler", params={"threshold": 0.9})

PASS = Score(value=0.9, reason="fine")
FAIL = Score(value=0.1, reason="wrong", breakdown={"accuracy": 0.1})
RECORDS: list[LabelRecord] = [
    Unvalidated(item_id="a", label={"answer": 4}, usage=Usage(input_tokens=7, output_tokens=2)),
    Failed(item_id="b", error="Undecidable: no answer"),
    Accepted(
        item_id="c",
        label={"answer": "teal"},
        validation=PASS,
        previous_attempts=[Attempt(label={"answer": "red"}, validation=FAIL)],
    ),
    Rejected(item_id="d", label={"answer": 5}, validation=FAIL),
    Unvalidated(item_id="b", label={"answer": 3}),
]


async def claim(store: RecordStore, spec: ComponentSpec) -> StoreHeader:
    return await store.open(spec.fingerprint(), spec)


async def records_of(store: RecordStore) -> list[LabelRecord]:
    return [record async for record in store.existing()]


class StoreContract:
    """Behavior every `RecordStore` keeps; subclass it and override the `connector` fixture."""

    @pytest.fixture
    def connector(self) -> OpenStore:
        """A function that returns a handle, new or not, onto one store that starts empty."""
        raise NotImplementedError("override `connector` in the integration's test class")

    async def test_the_first_labeler_claims_the_store_once(self, connector: OpenStore) -> None:
        first = connector()
        created = await claim(first, OWNER)
        empty = await records_of(first)
        await first.close()
        second = connector()

        resumed = await claim(second, OWNER_WITH_NEW_RUNTIME)
        await second.close()

        assert (created.fingerprint, created.spec) == (OWNER.fingerprint(), OWNER)
        assert empty == []
        assert resumed == created

    async def test_another_fingerprint_conflicts_and_changes_nothing(
        self, connector: OpenStore
    ) -> None:
        owner = connector()
        created = await claim(owner, OWNER)
        await owner.append(RECORDS[0])
        await owner.close()

        with pytest.raises(ResumeConflictError):
            await claim(connector(), OTHER)

        again = connector()
        assert await claim(again, OWNER) == created
        assert await records_of(again) == RECORDS[:1]
        await again.close()

    async def test_records_are_visible_after_reopen_in_append_order(
        self, connector: OpenStore
    ) -> None:
        writer = connector()
        await claim(writer, OWNER)
        for record in RECORDS:
            await writer.append(record)
        await writer.close()
        reader = connector()

        await claim(reader, OWNER)
        stored = await records_of(reader)
        await reader.close()

        assert stored == RECORDS

    async def test_the_latest_records_are_readable_without_claiming_the_store(
        self, connector: OpenStore
    ) -> None:
        writer = connector()
        await claim(writer, OWNER)
        for record in RECORDS:
            await writer.append(record)

        while_open = await connector().latest()
        await writer.close()
        after_close = await connector().latest()

        latest = {"a": RECORDS[0], "b": RECORDS[4], "c": RECORDS[2], "d": RECORDS[3]}
        assert while_open == after_close == latest

    async def test_concurrent_opens_agree_on_one_owner(self, connector: OpenStore) -> None:
        handles = [connector(), connector()]

        outcomes = await asyncio.gather(
            claim(handles[0], OWNER), claim(handles[1], OTHER), return_exceptions=True
        )
        for handle in handles:
            await handle.close()

        headers = [outcome for outcome in outcomes if isinstance(outcome, StoreHeader)]
        conflicts = [outcome for outcome in outcomes if isinstance(outcome, ResumeConflictError)]
        assert len(headers) == len(conflicts) == 1
        winner = OWNER if headers[0].fingerprint == OWNER.fingerprint() else OTHER
        later = connector()
        assert await claim(later, winner) == headers[0]
        await later.close()

    async def test_appending_before_open_is_an_error(self, connector: OpenStore) -> None:
        with pytest.raises(RuntimeError):
            await connector().append(RECORDS[0])

    async def test_spec_rebuilds_a_store_of_the_same_kind(self, connector: OpenStore) -> None:
        store = connector()

        rebuilt = build(store.spec())

        assert type(rebuilt) is type(store)
        assert rebuilt.spec() == store.spec()
