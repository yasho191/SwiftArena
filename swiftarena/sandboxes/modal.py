import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.connectors import DEFAULT_RETRY, RetryPolicy
from swiftarena.errors import SandboxError, TransientSandboxError
from swiftarena.sandboxes.base import WORKSPACE, Limits, OutputCapture, Sandbox

if TYPE_CHECKING:
    import modal
    from modal.container_process import ContainerProcess
    from modal.io_streams import StreamReader

APP_NAME = "swiftarena-sandbox"
MAX_LIFETIME_S = 24 * 60 * 60
READY_TIMEOUT_S = 300
# Modal buffers at most 16 MiB of stdin per write.
STDIN_CHUNK = 1 << 20


class ModalSandbox(Sandbox):
    """Jobs in Modal Sandboxes with networking blocked, under the Modal app `app_name`."""

    def __init__(
        self,
        app_name: str = APP_NAME,
        *,
        lifetime_s: int = 3600,
        max_sessions: int = 4,
        retry: RetryPolicy = DEFAULT_RETRY,
    ) -> None:
        if not 0 < lifetime_s <= MAX_LIFETIME_S:
            raise ValueError(f"lifetime_s must be from 1 to {MAX_LIFETIME_S}, Modal's limit")
        super().__init__(max_sessions=max_sessions, retry=retry)
        self.app_name = app_name
        self.lifetime_s = lifetime_s
        self._sandboxes: dict[str, modal.Sandbox] = {}

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            runtime={
                "app_name": self.app_name,
                "lifetime_s": self.lifetime_s,
                "max_sessions": self.max_sessions,
                "retry": self.retry,
            },
        )

    async def _create(self, image: str, limits: Limits) -> str:
        try:
            import modal
        except ImportError as error:
            raise SandboxError(
                "ModalSandbox needs modal; install it with `pip install 'swiftarena[modal]'`"
            ) from error

        name = f"swiftarena-{uuid.uuid4().hex}"
        try:
            with _provider_errors("starting the sandbox"):
                app = await modal.App.lookup.aio(self.app_name, create_if_missing=True)
                sandbox = await modal.Sandbox.create.aio(
                    "sleep",
                    "infinity",
                    app=app,
                    name=name,
                    image=modal.Image.from_registry(image).entrypoint([]),
                    block_network=True,
                    cpu=(limits.cpus, limits.cpus),
                    memory=(limits.memory_mb, limits.memory_mb),
                    timeout=self.lifetime_s,
                )
                self._sandboxes[name] = sandbox
                await sandbox.wait_until_ready.aio(timeout=READY_TIMEOUT_S)
                await sandbox.filesystem.make_directory.aio(WORKSPACE)
        except BaseException:
            # A create that failed or was cancelled may still have started the sandbox.
            with contextlib.suppress(SandboxError):
                await self._destroy(name)
            raise
        return name

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        async with self._calling(session, "writing files") as sandbox:
            for path, data in files.items():
                await sandbox.filesystem.write_bytes.aio(data, f"{WORKSPACE}/{path}")

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int:
        doing = f"running {command[0]!r}"
        async with self._calling(session, doing) as sandbox:
            process = await sandbox.exec.aio(*command, workdir=WORKSPACE, text=False)
            await asyncio.gather(
                _feed(process, stdin),
                _drain(process.stdout, stdout),
                _drain(process.stderr, stderr),
            )
            code = int(await process.wait.aio())
        # The job controls its exit code, so only the sandbox's state tells a lost session from
        # a failing job.
        if code and await self._stopped(session):
            raise TransientSandboxError(f"sandbox {session} stopped while {doing}")
        return code

    async def _destroy(self, session: str) -> None:
        import modal
        from modal.exception import NotFoundError, SandboxTimeoutError

        sandbox = self._sandboxes.pop(session, None)
        leftover = f"sandbox {session} may run until its {self.lifetime_s} s lifetime ends"
        # A sandbox that is not found, or that stopped at its lifetime, is already gone.
        with _provider_errors(leftover), contextlib.suppress(NotFoundError, SandboxTimeoutError):
            if sandbox is None:
                sandbox = await modal.Sandbox.from_name.aio(self.app_name, session)
            await sandbox.terminate.aio(wait=True)

    @contextlib.asynccontextmanager
    async def _calling(self, session: str, doing: str) -> AsyncIterator["modal.Sandbox"]:
        """The session's sandbox; a call that fails after the sandbox stopped lost the session."""
        try:
            with _provider_errors(doing):
                yield self._sandboxes[session]
        except SandboxError as error:
            if await self._stopped(session):
                raise TransientSandboxError(f"sandbox {session} stopped while {doing}") from error
            raise

    async def _stopped(self, session: str) -> bool:
        with _provider_errors(f"checking sandbox {session}"):
            return await self._sandboxes[session].poll.aio() is not None


@contextlib.contextmanager
def _provider_errors(doing: str) -> Iterator[None]:
    """Raise a Modal or network error as a sandbox error, transient when a repeat can succeed."""
    from modal import exception as modal_errors

    transient = (
        OSError,
        modal_errors.ConnectionError,
        modal_errors.InternalError,
        modal_errors.InternalFailure,
        modal_errors.ResourceExhaustedError,
        modal_errors.SandboxTerminatedError,
        modal_errors.ServiceError,
        modal_errors.TimeoutError,
    )
    try:
        yield
    except transient as error:
        raise TransientSandboxError(f"{doing}: {error!r}") from error
    except modal_errors.Error as error:
        raise SandboxError(f"{doing}: {error!r}") from error


async def _feed(process: "ContainerProcess[bytes]", data: bytes) -> None:
    from modal.exception import Error

    try:
        for start in range(0, len(data), STDIN_CHUNK):
            process.stdin.write(data[start : start + STDIN_CHUNK])
            await process.stdin.drain.aio()
        process.stdin.write_eof()
        await process.stdin.drain.aio()
    except Error:
        # Modal refuses stdin for a command that has exited, as a local pipe breaks.
        if await process.poll.aio() is None:
            raise


async def _drain(stream: "StreamReader[bytes]", capture: OutputCapture) -> None:
    async for chunk in stream:
        capture.write(chunk)
