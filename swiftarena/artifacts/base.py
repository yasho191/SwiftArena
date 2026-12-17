import hashlib
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, AsyncIterator
from tempfile import SpooledTemporaryFile
from typing import IO

from swiftarena.artifacts.keys import ReportKey
from swiftarena.artifacts.refs import ArtifactRef, Audience
from swiftarena.components import ComponentSpec
from swiftarena.errors import ArtifactError, ArtifactExistsError
from swiftarena.records import Digest

REPORT_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_BYTES = 2 * 1024 * 1024 * 1024
CHUNK_BYTES = 1 << 16
_SPOOL_BYTES = 8 * 1024 * 1024


def artifact_key(digest: Digest) -> str:
    """Where a content-addressed artifact lives: `artifacts/sha256/<hex>`."""
    return "artifacts/" + digest.replace(":", "/", 1)


class ArtifactStore(ABC):
    """Content-addressed artifacts, and create-only report and evidence objects, under one root.

    The public methods are a fixed template: they hash, cap sizes, check keys, and check digests.
    A store fills in the hooks, and `_put` must create its key only if the key is absent.
    """

    def __init__(self, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.max_bytes = max_bytes

    async def put(
        self, data: AsyncIterable[bytes], *, media_type: str, audience: Audience
    ) -> ArtifactRef:
        """Store bytes under their digest; storing the same bytes again is success."""
        with _Spool() as spool:
            await spool.fill(data, self.max_bytes, "an artifact")
            ref = ArtifactRef(
                digest=spool.digest, size=spool.size, media_type=media_type, audience=audience
            )
            key = artifact_key(ref.digest)
            if await self._head(key) is None:
                await self._put(key, spool.chunks())
        return ref

    async def get(self, ref: ArtifactRef) -> AsyncIterator[bytes]:
        """An artifact's bytes; the stream raises at its end when they fail the digest or size."""
        hasher, size = hashlib.sha256(), 0
        async for chunk in self._get(artifact_key(ref.digest)):
            size += len(chunk)
            if size > ref.size:
                raise ArtifactError(f"{ref.digest} holds more than its {ref.size} bytes")
            hasher.update(chunk)
            yield chunk
        if size != ref.size or f"sha256:{hasher.hexdigest()}" != ref.digest:
            raise ArtifactError(f"the object under {ref.digest} fails its digest")

    async def exists(self, ref: ArtifactRef) -> bool:
        return await self._head(artifact_key(ref.digest)) is not None

    async def create(self, key: str, data: AsyncIterable[bytes]) -> None:
        """Write a report or evidence object once; a second create raises `ArtifactExistsError`."""
        cap = REPORT_MAX_BYTES if key == _task_key(key).report() else self.max_bytes
        with _Spool() as spool:
            await spool.fill(data, cap, key)
            if not await self._put(key, spool.chunks()):
                raise ArtifactExistsError(f"{key} already exists")

    def read(self, key: str) -> AsyncIterator[bytes]:
        """A report or evidence object, by key."""
        _task_key(key)
        return self._get(key)

    def keys(self, prefix: str) -> AsyncIterator[str]:
        """Every key under `prefix`, in order; a key appears as soon as its create returns."""
        return self._list(prefix)

    @abstractmethod
    def spec(self) -> ComponentSpec: ...

    @abstractmethod
    async def _put(self, key: str, data: AsyncIterator[bytes]) -> bool:
        """Create `key` from `data` if it is absent and return True; return False if it exists."""

    @abstractmethod
    def _get(self, key: str) -> AsyncIterator[bytes]:
        """The object's bytes; raise `MissingArtifactError` when there is none."""

    @abstractmethod
    async def _head(self, key: str) -> int | None:
        """The object's size, or None when there is none."""

    @abstractmethod
    def _list(self, prefix: str) -> AsyncIterator[str]: ...


def _task_key(key: str) -> ReportKey:
    try:
        return ReportKey.parse(key)
    except ValueError as error:
        raise ArtifactError(f"{key!r} is not a report or evidence key") from error


class _Spool:
    """Bytes held in memory up to a point and on disk past it, hashed as they arrive."""

    def __init__(self) -> None:
        self._file: IO[bytes] = SpooledTemporaryFile(max_size=_SPOOL_BYTES)  # noqa: SIM115
        self.size = 0
        self.digest = Digest("")

    def __enter__(self) -> "_Spool":
        return self

    def __exit__(self, *_: object) -> None:
        self._file.close()

    async def fill(self, data: AsyncIterable[bytes], cap: int, what: str) -> None:
        hasher = hashlib.sha256()
        async for chunk in data:
            self.size += len(chunk)
            if self.size > cap:
                raise ArtifactError(f"{what} is over its cap of {cap} bytes")
            hasher.update(chunk)
            self._file.write(chunk)
        self.digest = Digest(f"sha256:{hasher.hexdigest()}")

    async def chunks(self) -> AsyncIterator[bytes]:
        self._file.seek(0)
        while chunk := self._file.read(CHUNK_BYTES):
            yield chunk
