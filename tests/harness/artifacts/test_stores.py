import os
from pathlib import Path

import pytest

from swiftarena.harness.artifacts import ArtifactStore, FileArtifactStore, MemoryArtifactStore
from swiftarena.harness.artifacts.base import DEFAULT_MAX_BYTES
from swiftarena.harness.testing.contracts import ArtifactStoreContract
from swiftarena.harness.testing.contracts.artifacts import KEY, MakeStore, chunks


class TestMemoryArtifactStore(ArtifactStoreContract):
    @pytest.fixture
    def connector(self) -> MakeStore:
        def make(*, max_bytes: int = DEFAULT_MAX_BYTES) -> ArtifactStore:
            return MemoryArtifactStore(max_bytes=max_bytes)

        return make

    @pytest.fixture
    def corrupt(self) -> object:
        def replace(store: ArtifactStore, key: str, data: bytes) -> None:
            assert isinstance(store, MemoryArtifactStore)
            store.objects[key] = data

        return replace


class TestFileArtifactStore(ArtifactStoreContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> MakeStore:
        def make(*, max_bytes: int = DEFAULT_MAX_BYTES) -> ArtifactStore:
            return FileArtifactStore(tmp_path / "store", max_bytes=max_bytes)

        return make

    @pytest.fixture
    def corrupt(self) -> object:
        def replace(store: ArtifactStore, key: str, data: bytes) -> None:
            assert isinstance(store, FileArtifactStore)
            path = store.root / key
            path.chmod(0o644)
            path.write_bytes(data)

        return replace


async def test_a_file_store_leaves_read_only_objects_and_no_partial_files(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path)

    await store.create(KEY.report(), chunks(b"{}"))

    assert (tmp_path / KEY.report()).stat().st_mode & 0o777 == 0o444
    assert os.listdir(tmp_path / ".partial") == []


async def test_a_new_file_store_on_the_same_root_finds_what_an_earlier_one_wrote(
    tmp_path: Path,
) -> None:
    await FileArtifactStore(tmp_path).create(KEY.report(), chunks(b"{}"))

    assert [key async for key in FileArtifactStore(tmp_path).keys("campaigns/")] == [KEY.report()]
