import asyncio
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from swiftarena.annotate.errors import ResumeConflictError
from swiftarena.annotate.labeler import LABEL_RECORD, Unvalidated
from swiftarena.annotate.stores import RunDirectory, StoreHeader, read_records
from swiftarena.annotate.testing.contracts import StoreContract
from swiftarena.annotate.testing.contracts.store import OWNER, RECORDS, OpenStore, claim
from swiftarena.components import ComponentSpec


class Sync(NamedTuple):
    inode: int
    size: int
    call: str


@pytest.fixture
def syncs(monkeypatch: pytest.MonkeyPatch) -> list[Sync]:
    """Each request to write a file through to stable storage, as the OS receives it."""
    received: list[Sync] = []

    def receive(descriptor: int, call: str) -> None:
        status = os.fstat(descriptor)
        received.append(Sync(status.st_ino, status.st_size, call))

    real_fsync = os.fsync

    def fsync(descriptor: int) -> None:
        receive(descriptor, "fsync")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)
    if sys.platform == "darwin":
        import fcntl

        real_fcntl = fcntl.fcntl

        def full_fsync(descriptor: int, command: int, *args: Any) -> Any:
            if command == fcntl.F_FULLFSYNC:
                receive(descriptor, "F_FULLFSYNC")
            return real_fcntl(descriptor, command, *args)

        monkeypatch.setattr(fcntl, "fcntl", full_fsync)
    return received


class TestRunDirectory(StoreContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> OpenStore:
        return lambda: RunDirectory(tmp_path / "run")


def test_racing_processes_agree_on_one_owner(tmp_path: Path) -> None:
    specs = [ComponentSpec(type="labeler", params={"seed": seed}) for seed in range(8)]
    start = threading.Barrier(len(specs))

    def open_in_own_loop(spec: ComponentSpec) -> StoreHeader | None:
        async def open_and_close() -> StoreHeader:
            store = RunDirectory(tmp_path)
            header = await claim(store, spec)
            await store.close()
            return header

        start.wait()
        try:
            return asyncio.run(open_and_close())
        except ResumeConflictError:
            return None

    with ThreadPoolExecutor(len(specs)) as pool:
        owners = [header for header in pool.map(open_in_own_loop, specs) if header]

    assert len(owners) == 1
    assert StoreHeader.model_validate_json((tmp_path / "labeler.json").read_text()) == owners[0]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["labeler.json", "records.jsonl"]


def test_reading_skips_a_record_still_being_written_and_changes_nothing(tmp_path: Path) -> None:
    async def write() -> None:
        store = RunDirectory(tmp_path)
        await claim(store, OWNER)
        for record in RECORDS[:2]:
            await store.append(record)
        await store.close()

    asyncio.run(write())
    records_file = tmp_path / "records.jsonl"
    with records_file.open("ab") as file:
        file.write(LABEL_RECORD.dump_json(RECORDS[2])[:-10])
    written = records_file.read_bytes()

    latest = read_records(RunDirectory(tmp_path))

    assert latest == {"a": RECORDS[0], "b": RECORDS[1]}
    assert records_file.read_bytes() == written


def test_reading_a_path_with_no_run_creates_nothing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_records(RunDirectory(tmp_path / "missing"))
    assert list(tmp_path.iterdir()) == []


async def test_an_append_returns_once_a_sync_covers_its_record(
    tmp_path: Path, syncs: list[Sync]
) -> None:
    store = RunDirectory(tmp_path)
    await claim(store, OWNER)
    records_file = os.stat(store.records_file).st_ino
    records = [Unvalidated(item_id=f"item-{n}", label={"n": n}) for n in range(50)]

    async def append(record: Unvalidated) -> None:
        await store.append(record)
        synced = max(sync.size for sync in syncs if sync.inode == records_file)
        assert LABEL_RECORD.dump_json(record) + b"\n" in store.records_file.read_bytes()[:synced]

    await asyncio.gather(*map(append, records))
    await store.close()

    record_syncs = [sync for sync in syncs if sync.inode == records_file]
    assert len(record_syncs) < len(records)
    full = "F_FULLFSYNC" if sys.platform == "darwin" else "fsync"
    assert {sync.call for sync in record_syncs} == {full}


async def test_the_header_and_the_records_file_are_synced_when_a_run_opens(
    tmp_path: Path, syncs: list[Sync]
) -> None:
    store = RunDirectory(tmp_path / "run")

    await claim(store, OWNER)
    await store.close()

    synced = {sync.inode for sync in syncs}
    assert {os.stat(tmp_path / "run" / name).st_ino for name in ("labeler.json", ".")} <= synced
