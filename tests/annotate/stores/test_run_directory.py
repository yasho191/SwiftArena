import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from swiftarena.annotate.errors import ResumeConflictError
from swiftarena.annotate.stores import RunDirectory, StoreHeader
from swiftarena.annotate.testing.contracts import StoreContract
from swiftarena.annotate.testing.contracts.store import OpenStore, claim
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
