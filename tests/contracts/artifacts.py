import asyncio
import hashlib
from collections.abc import AsyncIterator, Callable
from typing import Protocol

import pytest

from swiftarena.artifacts.base import (
    DEFAULT_MAX_BYTES,
    REPORT_MAX_BYTES,
    ArtifactStore,
    artifact_key,
)
from swiftarena.artifacts.records import ReportKey
from swiftarena.components import build
from swiftarena.errors import ArtifactError, ArtifactExistsError, MissingArtifactError
from swiftarena.records import CampaignId, TargetName, TaskId


class MakeStore(Protocol):
    def __call__(self, *, max_bytes: int = DEFAULT_MAX_BYTES) -> ArtifactStore: ...


Corrupt = Callable[[ArtifactStore, str, bytes], None]

KEY = ReportKey(
    campaign=CampaignId("cmp-01jf0000000000000000000000"),
    experiment="campaign",
    target=TargetName("h100-vllm"),
    stage="aa",
    task=TaskId("ab" * 32),
    epoch=1,
)


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def collect(stream: AsyncIterator[bytes]) -> bytes:
    return b"".join([chunk async for chunk in stream])


class ArtifactStoreContract:
    """Behavior every `ArtifactStore` keeps; subclass it and override `connector` and `corrupt`."""

    @pytest.fixture
    def connector(self) -> MakeStore:
        """A function that returns a new, empty store on the backend under test."""
        raise NotImplementedError("override `connector` in the integration's test class")

    @pytest.fixture
    def corrupt(self) -> Corrupt:
        """A function that replaces the bytes under a key behind the store's back."""
        raise NotImplementedError("override `corrupt` in the integration's test class")

    async def test_an_artifact_round_trips_under_its_digest(self, connector: MakeStore) -> None:
        store = connector()

        ref = await store.put(
            chunks(b"tuned ", b"config"), media_type="text/plain", audience="campaign"
        )

        assert ref.digest == "sha256:" + hashlib.sha256(b"tuned config").hexdigest()
        assert (ref.size, ref.audience) == (12, "campaign")
        assert await store.exists(ref)
        assert await collect(store.get(ref)) == b"tuned config"

    async def test_putting_the_same_bytes_again_is_success(self, connector: MakeStore) -> None:
        store = connector()
        first = await store.put(chunks(b"x"), media_type="text/plain", audience="campaign")

        again = await store.put(chunks(b"x"), media_type="text/plain", audience="campaign")

        assert again == first
        assert [key async for key in store.keys("artifacts/")] == [artifact_key(first.digest)]

    @pytest.mark.parametrize(
        ("tampered", "error"),
        [(b"GENUINE", "fails its digest"), (b"genuine!", "more than its 7 bytes")],
        ids=["same-size", "longer"],
    )
    async def test_a_read_checks_the_digest_and_size(
        self, connector: MakeStore, corrupt: Corrupt, tampered: bytes, error: str
    ) -> None:
        store = connector()
        ref = await store.put(chunks(b"genuine"), media_type="text/plain", audience="evaluator")
        corrupt(store, artifact_key(ref.digest), tampered)

        with pytest.raises(ArtifactError, match=error):
            await collect(store.get(ref))

    async def test_an_artifact_past_the_cap_is_refused(self, connector: MakeStore) -> None:
        store = connector(max_bytes=8)

        with pytest.raises(ArtifactError, match="cap"):
            await store.put(chunks(b"12345", b"6789"), media_type="text/plain", audience="campaign")

        assert [key async for key in store.keys("artifacts/")] == []

    async def test_a_report_is_written_once(self, connector: MakeStore) -> None:
        store = connector()
        await store.create(KEY.report(), chunks(b'{"verdict": "pass"}'))

        with pytest.raises(ArtifactExistsError):
            await store.create(KEY.report(), chunks(b'{"verdict": "fail"}'))

        assert await collect(store.read(KEY.report())) == b'{"verdict": "pass"}'

    async def test_of_two_concurrent_creates_exactly_one_wins(self, connector: MakeStore) -> None:
        store = connector()
        bodies = [bytes([n]) * 300_000 for n in range(2)]

        results = await asyncio.gather(
            *(store.create(KEY.report(), chunks(body)) for body in bodies), return_exceptions=True
        )

        assert sorted(type(r).__name__ for r in results) == ["ArtifactExistsError", "NoneType"]
        assert await collect(store.read(KEY.report())) == bodies[results.index(None)]

    async def test_a_new_key_is_listed_at_once(self, connector: MakeStore) -> None:
        store = connector()
        await store.create(KEY.evidence("samples.jsonl"), chunks(b"{}\n"))
        await store.create(KEY.report(), chunks(b"{}"))

        assert [key async for key in store.keys("campaigns/")] == [KEY.report()]
        assert [key async for key in store.keys("evaluators/cmp-")] == [
            KEY.evidence("samples.jsonl")
        ]

    async def test_a_report_past_four_mib_is_refused(self, connector: MakeStore) -> None:
        store = connector()

        with pytest.raises(ArtifactError, match="cap"):
            await store.create(KEY.report(), chunks(b"x" * (REPORT_MAX_BYTES + 1)))

        assert [key async for key in store.keys("campaigns/")] == []

    @pytest.mark.parametrize(
        "key",
        [
            "artifacts/sha256/" + "ab" * 32,
            "campaigns/x/results/report.json",
            "../campaigns/report.json",
        ],
        ids=["artifact", "short", "escape"],
    )
    async def test_create_and_read_take_only_report_and_evidence_keys(
        self, connector: MakeStore, key: str
    ) -> None:
        store = connector()

        with pytest.raises(ArtifactError, match="report or evidence key"):
            await store.create(key, chunks(b"x"))
        with pytest.raises(ArtifactError, match="report or evidence key"):
            store.read(key)

    async def test_a_missing_object_raises(self, connector: MakeStore) -> None:
        with pytest.raises(MissingArtifactError):
            await collect(connector().read(KEY.report()))

    def test_the_spec_rebuilds_the_store(self, connector: MakeStore) -> None:
        store = connector()

        rebuilt = build(store.spec(), registry_only=True)

        assert type(rebuilt) is type(store)
        assert rebuilt.spec() == store.spec()
