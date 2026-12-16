import asyncio
import contextlib
import logging
import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO

from swiftarena.annotate.labeler import LABEL_RECORD, LabelRecord
from swiftarena.annotate.stores.base import RecordStore, StoreHeader
from swiftarena.components import ComponentSpec, spec_of

if sys.platform == "darwin":
    import fcntl

logger = logging.getLogger("swiftarena")


class RunDirectory(RecordStore):
    """A directory with `labeler.json`, the store header, and append-only `records.jsonl`."""

    _appender: BinaryIO
    _syncing: asyncio.Lock
    _written: int
    _synced: int

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.labeler_file = self.path / "labeler.json"
        self.records_file = self.path / "records.jsonl"

    def spec(self) -> ComponentSpec:
        return spec_of(self, path=str(self.path))

    async def _claim(self, header: StoreHeader) -> StoreHeader:
        self.path.mkdir(parents=True, exist_ok=True)
        _create_if_absent(self.labeler_file, header.model_dump_json(indent=2) + "\n")
        return StoreHeader.model_validate_json(self.labeler_file.read_bytes())

    async def _open(self) -> None:
        if self.records_file.exists() and _truncate_partial_line(self.records_file):
            logger.warning("removed a partially written last line from %s", self.records_file)
        self._appender = self.records_file.open("ab")
        _sync_directory(self.path)
        self._syncing = asyncio.Lock()
        self._written = self._synced = 0

    async def _records(self) -> AsyncIterator[LabelRecord]:
        with self.records_file.open("rb") as lines:
            for line in lines:
                # A last line without its newline is a record that a writer hasn't finished.
                if line.endswith(b"\n"):
                    yield LABEL_RECORD.validate_json(line)

    async def _append(self, record: LabelRecord) -> None:
        self._appender.write(LABEL_RECORD.dump_json(record) + b"\n")
        self._written += 1
        await self._sync_through(self._written)

    async def _sync_through(self, record: int) -> None:
        # Group commit: one sync covers every record written before it starts, so the appends
        # that finish while a sync runs share the next one instead of queueing a sync each.
        async with self._syncing:
            if self._synced >= record:
                return
            written = self._written
            self._appender.flush()
            await asyncio.to_thread(_sync, self._appender.fileno())
            self._synced = written

    async def _close(self) -> None:
        self._appender.close()


def _create_if_absent(path: Path, text: str) -> None:
    # A hard link fails if the target exists, so of two racing writers exactly one wins, and
    # nobody can read the file before its content is complete.
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    with temporary.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        _sync(file.fileno())
    try:
        with contextlib.suppress(FileExistsError):
            os.link(temporary, path)
    finally:
        temporary.unlink()


def _truncate_partial_line(path: Path, chunk_size: int = 1 << 16) -> bool:
    with path.open("rb+") as file:
        end = file.seek(0, os.SEEK_END)
        cut = 0
        position = end
        while position > 0:
            start = max(0, position - chunk_size)
            file.seek(start)
            newline = file.read(position - start).rfind(b"\n")
            if newline != -1:
                cut = start + newline + 1
                break
            position = start
        if cut == end:
            return False
        file.truncate(cut)
        return True


def _sync(descriptor: int) -> None:
    """Write a file's data through to stable storage."""
    if sys.platform == "darwin":
        # macOS fsync leaves data in the drive's cache; F_FULLFSYNC flushes it. A filesystem
        # without F_FULLFSYNC, such as SMB, refuses it, and gets fsync.
        with contextlib.suppress(OSError):
            fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
            return
    os.fsync(descriptor)


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        _sync(descriptor)
    finally:
        os.close(descriptor)
