import asyncio
import contextlib
import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.errors import ArtifactError, MissingArtifactError
from swiftarena.harness.artifacts.base import CHUNK_BYTES, DEFAULT_MAX_BYTES, ArtifactStore

_PARTIAL = ".partial"


class FileArtifactStore(ArtifactStore):
    """An artifact store in a directory, with the bucket's key layout; objects are read-only.

    A write lands in a synced temporary file, which is hard-linked into place. A link fails when
    the name exists, so two creates of one key leave exactly one object, whole.
    """

    def __init__(self, root: str | Path, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        super().__init__(max_bytes=max_bytes)
        self.root = Path(root)

    def spec(self) -> ComponentSpec:
        return spec_of(self, root=str(self.root), max_bytes=self.max_bytes)

    async def _put(self, key: str, data: AsyncIterator[bytes]) -> bool:
        target = self._path(key)
        partial = self.root / _PARTIAL
        await asyncio.to_thread(partial.mkdir, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=partial)
        try:
            with os.fdopen(descriptor, "wb") as file:
                async for chunk in data:
                    await asyncio.to_thread(file.write, chunk)
                await asyncio.to_thread(_sync, file.fileno())
            return await asyncio.to_thread(_link, temporary, target)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)

    async def _get(self, key: str) -> AsyncIterator[bytes]:
        try:
            file = await asyncio.to_thread(open, self._path(key), "rb")
        except FileNotFoundError:
            raise MissingArtifactError(f"no object under {key}") from None
        with file:
            while chunk := await asyncio.to_thread(file.read, CHUNK_BYTES):
                yield chunk

    async def _head(self, key: str) -> int | None:
        try:
            return (await asyncio.to_thread(self._path(key).stat)).st_size
        except FileNotFoundError:
            return None

    async def _list(self, prefix: str) -> AsyncIterator[str]:
        for key in await asyncio.to_thread(self._walk, prefix):
            yield key

    def _walk(self, prefix: str) -> list[str]:
        start = self.root / prefix.rpartition("/")[0]
        keys = []
        for directory, _, files in os.walk(start):
            for name in files:
                key = (Path(directory) / name).relative_to(self.root).as_posix()
                if key.startswith(prefix) and not key.startswith(_PARTIAL + "/"):
                    keys.append(key)
        return sorted(keys)

    def _path(self, key: str) -> Path:
        parts = key.split("/")
        if any(part in {"", ".", ".."} for part in parts) or parts[0] == _PARTIAL:
            raise ArtifactError(f"{key!r} is not a store key")
        return self.root.joinpath(*parts)


def _sync(descriptor: int) -> None:
    os.fchmod(descriptor, 0o444)
    os.fsync(descriptor)


def _link(temporary: str, target: Path) -> bool:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(temporary, target)
    except FileExistsError:
        return False
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return True
