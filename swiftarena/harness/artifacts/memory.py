from collections.abc import AsyncIterator

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.errors import MissingArtifactError
from swiftarena.harness.artifacts.base import CHUNK_BYTES, DEFAULT_MAX_BYTES, ArtifactStore


class MemoryArtifactStore(ArtifactStore):
    """An artifact store in a dict, for offline tests."""

    def __init__(self, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        super().__init__(max_bytes=max_bytes)
        self.objects: dict[str, bytes] = {}

    def spec(self) -> ComponentSpec:
        return spec_of(self, max_bytes=self.max_bytes)

    async def _put(self, key: str, data: AsyncIterator[bytes]) -> bool:
        body = b"".join([chunk async for chunk in data])
        # No await between the check and the write, so of two concurrent creates one wins.
        if key in self.objects:
            return False
        self.objects[key] = body
        return True

    async def _get(self, key: str) -> AsyncIterator[bytes]:
        if key not in self.objects:
            raise MissingArtifactError(f"no object under {key}")
        body = self.objects[key]
        for start in range(0, len(body), CHUNK_BYTES):
            yield body[start : start + CHUNK_BYTES]

    async def _head(self, key: str) -> int | None:
        body = self.objects.get(key)
        return None if body is None else len(body)

    async def _list(self, prefix: str) -> AsyncIterator[str]:
        for key in sorted(self.objects):
            if key.startswith(prefix):
                yield key
