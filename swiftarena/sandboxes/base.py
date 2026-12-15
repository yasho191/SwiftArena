import asyncio
import re
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import ClassVar, Literal

from swiftarena.components import ComponentSpec
from swiftarena.connectors import DEFAULT_RETRY, PerLoop, RetryPolicy
from swiftarena.errors import SandboxError, TransientSandboxError

WORKSPACE = "/workspace"
_PINNED_IMAGE = re.compile(r"(?:[^@\s]+@)?sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Limits:
    """What a session may use: CPUs, memory, seconds per command, output bytes kept per stream."""

    cpus: float = 1.0
    memory_mb: int = 2048
    timeout_s: float = 60.0
    output_bytes: int = 1 << 20

    def __post_init__(self) -> None:
        if min(self.cpus, self.memory_mb, self.timeout_s) <= 0 or self.output_bytes < 0:
            raise ValueError(f"limits must be positive: {self}")


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True)
class Job:
    """A command to run in a fresh session, after its files are written under /workspace."""

    image: str
    command: Sequence[str]
    files: Mapping[str, bytes] = field(default_factory=dict)
    stdin: bytes = b""
    limits: Limits = DEFAULT_LIMITS


@dataclass(frozen=True)
class JobResult:
    """A command's exit code, its output up to `output_bytes` per stream, and its wall time."""

    exit_code: int | None
    stdout: bytes
    stderr: bytes
    seconds: float

    @property
    def timed_out(self) -> bool:
        """The command ran past its timeout and was stopped, so it has no exit code."""
        return self.exit_code is None


class OutputCapture:
    """One output stream, kept up to `limit` bytes; whatever follows is dropped."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._kept = bytearray()

    def write(self, data: bytes) -> None:
        self._kept += data[: self.limit - len(self._kept)]

    def getvalue(self) -> bytes:
        return bytes(self._kept)


SessionState = Literal["open", "used", "spent", "closed"]


class Session:
    """A warm sandbox from `Sandbox.session`: files and processes persist until its block ends."""

    def __init__(self, sandbox: "Sandbox", id: str, image: str, limits: Limits) -> None:
        self.id = id
        self.image = image
        self.limits = limits
        self._sandbox = sandbox
        self._state: SessionState = "open"

    async def write(self, files: Mapping[str, bytes]) -> None:
        """Write each file under /workspace; a path that leaves it raises `SandboxError`."""
        self._require_open()
        for path in files:
            _check_path(path)
        if files:
            await self._sandbox._write(self.id, files)

    async def exec(self, command: Sequence[str], *, stdin: bytes = b"") -> JobResult:
        """Run `command` in /workspace; a timeout returns `timed_out` and spends the session."""
        self._require_open()
        if isinstance(command, str) or not command:
            raise ValueError(f"command must be a non-empty list of arguments, not {command!r}")
        if self._sandbox.single_command:
            self._state = "used"
        await self._sandbox._launch(self.id, list(command), stdin)
        stdout = OutputCapture(self.limits.output_bytes)
        stderr = OutputCapture(self.limits.output_bytes)
        deadline = asyncio.timeout(self.limits.timeout_s + self._sandbox.timeout_grace_s)
        exit_code: int | None = None
        started = time.monotonic()
        try:
            async with deadline:
                exit_code = await self._sandbox._exec(self.id, list(command), stdin, stdout, stderr)
        except TimeoutError:
            if not deadline.expired():
                raise
        if exit_code is None:
            # The provider may still be running the command, so later commands could share
            # its CPU, memory, and files.
            self._state = "spent"
        seconds = time.monotonic() - started
        return JobResult(exit_code, stdout.getvalue(), stderr.getvalue(), seconds)

    def _require_open(self) -> None:
        if self._state == "spent":
            raise RuntimeError("a command in this session timed out; open a new session")
        if self._state == "used":
            sandbox = type(self._sandbox).__name__
            raise RuntimeError(f"{sandbox} runs one command per session; open a new session")
        if self._state == "closed":
            raise RuntimeError("the session is closed; use it inside its `async with` block")


class Sandbox(ABC):
    """Runs untrusted commands with no network and under limits; a subclass writes the hooks."""

    timeout_grace_s: ClassVar[float] = 2.0
    """Seconds the client waits past `timeout_s` for the provider to start and stop a command."""

    single_command: ClassVar[bool] = False
    """Each session runs one command, for a provider that can't reach a machine once it boots."""

    def __init__(self, *, max_sessions: int = 4, retry: RetryPolicy = DEFAULT_RETRY) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be at least 1")
        self.max_sessions = max_sessions
        self.retry = retry
        self._slots = PerLoop(lambda: asyncio.Semaphore(max_sessions))

    async def run(self, job: Job) -> JobResult:
        """Run `job` in a fresh session and destroy it; a transient failure reruns the whole job."""
        attempt = 1
        while True:
            try:
                async with self.session(job.image, job.limits) as session:
                    await session.write(job.files)
                    return await session.exec(job.command, stdin=job.stdin)
            except SandboxError as error:
                if not error.retryable or attempt == self.retry.max_attempts:
                    raise
            await asyncio.sleep(self.retry.delay(attempt))
            attempt += 1

    @asynccontextmanager
    async def session(self, image: str, limits: Limits = DEFAULT_LIMITS) -> AsyncIterator[Session]:
        """A fresh session on `image`, destroyed when the block ends, however it ends."""
        if not _PINNED_IMAGE.fullmatch(image):
            raise SandboxError(
                f"image {image!r} is not pinned by digest; use a reference such as "
                "python:3.12-slim@sha256:<digest>, so a moved tag can't change what runs"
            )
        async with await self._slots.get():
            session = Session(self, await self._create(image, limits), image, limits)
            try:
                yield session
            finally:
                session._state = "closed"
                try:
                    await self._destroy(session.id)
                except TransientSandboxError as error:
                    # The session may still exist, so a rerun of the job would leave another.
                    raise SandboxError(f"session {session.id} may still exist: {error}") from error

    @abstractmethod
    def spec(self) -> ComponentSpec: ...

    @abstractmethod
    async def _create(self, image: str, limits: Limits) -> str:
        """Start an isolated session with no network under `limits`; a failure leaves none."""

    @abstractmethod
    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        """Write each file at its path under /workspace; paths are relative and stay inside it."""

    async def _launch(  # noqa: B027 - an optional hook; most providers start the command in `_exec`
        self, session: str, command: Sequence[str], stdin: bytes
    ) -> None:
        """Start `command` before `timeout_s` counts, for a provider that boots a machine for it."""

    @abstractmethod
    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int | None:
        """Run `command` in /workspace on `stdin`, stream its output, and return its exit code.

        Return None when the provider itself stopped the command at `timeout_s`.
        """

    @abstractmethod
    async def _destroy(self, session: str) -> None:
        """Remove the session and everything in it; a session already gone is not an error."""


def _check_path(path: str) -> None:
    pure = PurePosixPath(path)
    if not pure.parts or pure.is_absolute() or ".." in pure.parts or "\0" in path:
        raise SandboxError(f"file path {path!r} must be relative and stay inside {WORKSPACE}")
