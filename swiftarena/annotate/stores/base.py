import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from pydantic import BaseModel, ConfigDict

from swiftarena._version import __version__
from swiftarena.annotate.errors import ResumeConflictError
from swiftarena.annotate.labeler import LabelRecord
from swiftarena.components import ComponentSpec


class StoreHeader(BaseModel):
    """The labeler that owns a store: its fingerprint, its spec, and the version that claimed it."""

    model_config = ConfigDict(frozen=True)

    fingerprint: str
    spec: ComponentSpec
    swiftarena: str


class RecordStore(ABC):
    """The records of one labeler configuration; a subclass writes the hooks."""

    _is_open = False

    async def open(self, fingerprint: str, spec: ComponentSpec) -> StoreHeader:
        """Claim the store and return its header; another owner raises `ResumeConflictError`."""
        header = StoreHeader(fingerprint=fingerprint, spec=spec, swiftarena=__version__)
        stored = await self._claim(header)
        if stored.fingerprint != fingerprint:
            raise ResumeConflictError(
                f"{type(self).__name__} {self.spec().params} belongs to labeler "
                f"{stored.fingerprint[:12]}, not {fingerprint[:12]}; "
                "use a new store for a new configuration"
            )
        await self._open()
        self._is_open = True
        return stored

    def existing(self) -> AsyncIterator[LabelRecord]:
        """Every record in the order it was appended."""
        self._require_open()
        return self._records()

    async def latest(self) -> dict[str, LabelRecord]:
        """The latest record for each item id, read without claiming or opening the store."""
        return {record.item_id: record async for record in self._records()}

    async def append(self, record: LabelRecord) -> None:
        """Store `record`; it is durable when this returns."""
        self._require_open()
        await self._append(record)

    async def close(self) -> None:
        if self._is_open:
            self._is_open = False
            await self._close()

    def _require_open(self) -> None:
        if not self._is_open:
            raise RuntimeError(f"open the {type(self).__name__} first")

    @abstractmethod
    def spec(self) -> ComponentSpec: ...

    @abstractmethod
    async def _claim(self, header: StoreHeader) -> StoreHeader:
        """Store `header` unless the store has one, atomically, and return the stored header."""

    @abstractmethod
    def _records(self) -> AsyncIterator[LabelRecord]:
        """Every record in append order, whether or not the store is open; changes nothing."""

    @abstractmethod
    async def _append(self, record: LabelRecord) -> None: ...

    async def _open(self) -> None:  # noqa: B027
        """Prepare to read and append; runs only after a successful claim."""

    async def _close(self) -> None:  # noqa: B027
        """Release what `_open` acquired."""


def read_records(store: RecordStore) -> dict[str, LabelRecord]:
    """`store.latest()` for code that has no event loop."""
    return asyncio.run(store.latest())
