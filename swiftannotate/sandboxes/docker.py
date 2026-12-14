import asyncio
import contextlib
import io
import os
import tarfile
import time
import uuid
from asyncio.subprocess import PIPE, Process
from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

from swiftannotate.components import ComponentSpec, spec_of
from swiftannotate.connectors import DEFAULT_RETRY, RetryPolicy
from swiftannotate.errors import SandboxError, TransientSandboxError
from swiftannotate.sandboxes.base import WORKSPACE, Limits, OutputCapture, Sandbox

LOCAL_SOCKET = "unix:///var/run/docker.sock"
LABEL = "swiftannotate.sandbox"
# Jobs and the process that keeps the container alive run as two different non-root users, so
# a job can't signal that process and stop its own container to turn a failure into an error.
JOB_USER = "65534:65534"
KEEPER_USER = "65533:65533"
PIDS_LIMIT = 256

_TRANSIENT = (
    "cannot connect to the docker daemon",
    "connection refused",
    "connection reset",
    "context deadline exceeded",
    "error during connect",
    "i/o timeout",
    "service unavailable",
    "tls handshake timeout",
    "toomanyrequests",
)
_GONE = ("no such container", "no such object", "is already in progress")


class DockerSandbox(Sandbox):
    """Jobs in containers with no network, on the local Docker daemon or an `ssh://` host."""

    def __init__(
        self,
        docker_host: str | None = None,
        *,
        max_sessions: int = 4,
        retry: RetryPolicy = DEFAULT_RETRY,
    ) -> None:
        super().__init__(max_sessions=max_sessions, retry=retry)
        self.docker_host = docker_host
        self._host = _checked_host(docker_host)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            runtime={
                "docker_host": self.docker_host,
                "max_sessions": self.max_sessions,
                "retry": self.retry,
            },
        )

    async def _create(self, image: str, limits: Limits) -> str:
        name = f"swiftannotate-{uuid.uuid4().hex}"
        try:
            code, _, stderr = await self._docker("run", *_run_arguments(name, image, limits))
            if code:
                raise _error("starting the container", stderr)
        except BaseException:
            # A `docker run` that failed or was cancelled may still have created the container.
            with contextlib.suppress(SandboxError):
                await self._destroy(name)
            raise
        return name

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        untar = ["tar", "-x", "-f", "-", "-C", WORKSPACE]
        code, _, stderr = await self._docker(*_exec_options(session), *untar, stdin=_tar(files))
        if code:
            if not await self._running(session):
                raise TransientSandboxError(f"container {session} stopped while files were written")
            raise _error("writing files, which needs tar in the image", stderr)

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int:
        process = await self._start(*_exec_options(session), *command)
        assert process.stdin and process.stdout and process.stderr
        try:
            await asyncio.gather(
                _feed(process.stdin, stdin),
                _drain(process.stdout, stdout),
                _drain(process.stderr, stderr),
            )
            code = await process.wait()
        finally:
            await _stop(process)
        # The CLI's own failures also exit non-zero, and the job controls what stderr says, so
        # only the container's state tells a lost session from a failing job.
        if code and not await self._running(session):
            raise TransientSandboxError(f"container {session} stopped while {command[0]!r} ran")
        return code

    async def _destroy(self, session: str) -> None:
        code, _, stderr = await self._docker("rm", "--force", session)
        if code and not _says(stderr, _GONE):
            raise SandboxError(
                f"container {session} may still be running; remove it with "
                f"`docker rm --force {session}`: {_text(stderr)}"
            )

    async def _running(self, session: str) -> bool:
        state = ["inspect", "--type", "container", "--format", "{{.State.Running}}", session]
        code, stdout, stderr = await self._docker(*state)
        if code and not _says(stderr, _GONE):
            raise _error("inspecting the container", stderr)
        return code == 0 and stdout.strip() == b"true"

    async def _docker(self, *args: str, stdin: bytes = b"") -> tuple[int, bytes, bytes]:
        process = await self._start(*args)
        try:
            stdout, stderr = await process.communicate(stdin)
        finally:
            await _stop(process)
        assert process.returncode is not None
        return process.returncode, stdout, stderr

    async def _start(self, *args: str) -> Process:
        try:
            return await asyncio.create_subprocess_exec(
                "docker", "--host", self._host, *args, stdin=PIPE, stdout=PIPE, stderr=PIPE
            )
        except FileNotFoundError as error:
            raise SandboxError("the docker CLI is not on PATH") from error


def _checked_host(docker_host: str | None) -> str:
    host = docker_host if docker_host is not None else os.environ.get("DOCKER_HOST", LOCAL_SOCKET)
    url = urlsplit(host)
    if (url.scheme == "unix" and url.path) or (url.scheme == "ssh" and url.hostname):
        return host
    source = "docker_host" if docker_host is not None else "DOCKER_HOST"
    raise ValueError(
        f"{source} is {host!r}; DockerSandbox reaches Docker only through a unix:// socket "
        "or an ssh:// host, never an open TCP port"
    )


def _run_arguments(name: str, image: str, limits: Limits) -> list[str]:
    scratch = f"rw,exec,nosuid,nodev,size={limits.memory_mb}m,mode=1777"
    return [
        *("--detach", "--rm", "--init", "--name", name, "--label", LABEL),
        *("--network", "none", "--read-only"),
        *("--tmpfs", f"{WORKSPACE}:{scratch}", "--tmpfs", f"/tmp:{scratch}"),
        *("--workdir", WORKSPACE, "--env", "HOME=/tmp", "--user", KEEPER_USER),
        *("--cap-drop", "ALL", "--security-opt", "no-new-privileges"),
        *("--pids-limit", str(PIDS_LIMIT), "--cpus", str(limits.cpus)),
        *("--memory", f"{limits.memory_mb}m", "--memory-swap", f"{limits.memory_mb}m"),
        *("--entrypoint", "sleep", image, "infinity"),
    ]


def _exec_options(session: str) -> list[str]:
    return ["exec", "--interactive", "--user", JOB_USER, session]


def _tar(files: Mapping[str, bytes]) -> bytes:
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for path, data in files.items():
            member = tarfile.TarInfo(path)
            member.size, member.mode, member.mtime = len(data), 0o644, int(time.time())
            tar.addfile(member, io.BytesIO(data))
    return archive.getvalue()


async def _feed(writer: asyncio.StreamWriter, data: bytes) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        writer.write(data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()


async def _drain(reader: asyncio.StreamReader, capture: OutputCapture) -> None:
    while chunk := await reader.read(1 << 16):
        capture.write(chunk)


async def _stop(process: Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


def _error(doing: str, stderr: bytes) -> SandboxError:
    transient = _says(stderr, _TRANSIENT)
    return (TransientSandboxError if transient else SandboxError)(f"{doing}: {_text(stderr)}")


def _says(stderr: bytes, markers: tuple[str, ...]) -> bool:
    text = _text(stderr).lower()
    return any(marker in text for marker in markers)


def _text(stderr: bytes) -> str:
    return stderr.decode(errors="replace").strip()
