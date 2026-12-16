import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from swiftarena.annotate.errors import ResumeConflictError
from swiftarena.annotate.labeler import LABEL_RECORD
from swiftarena.annotate.stores import RunDirectory, StoreHeader, read_records
from swiftarena.annotate.testing.contracts import StoreContract
from swiftarena.annotate.testing.contracts.store import OWNER, RECORDS, OpenStore, claim
from swiftarena.components import ComponentSpec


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
