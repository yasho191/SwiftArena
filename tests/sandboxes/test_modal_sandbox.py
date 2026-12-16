"""ModalSandbox against a fake `modal` package that records each call and answers from a script."""

import asyncio
import builtins
import dataclasses
import subprocess
import sys
import types
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from swiftarena.components import build
from swiftarena.connectors import RetryPolicy
from swiftarena.errors import SandboxError
from swiftarena.sandboxes import Job, Limits, ModalSandbox
from swiftarena.sandboxes.modal import MAX_LIFETIME_S

IMAGE = "python:3.12-slim@sha256:" + "5b" * 32
RETRY = RetryPolicy(max_attempts=3, base_delay=0.0)
STDIN_BUFFER = 16 * 1024 * 1024

# The `modal.exception` classes the tests use, each after its base, as `modal` defines them.
EXCEPTIONS: dict[str, str | None] = {
    "Error": None,
    "AuthError": "Error",
    "ConnectionError": "Error",
    "InternalError": "Error",
    "InternalFailure": "Error",
    "InvalidError": "Error",
    "ConflictError": "InvalidError",
    "NotFoundError": "Error",
    "RemoteError": "Error",
    "ImageBuildError": "RemoteError",
    "ResourceExhaustedError": "Error",
    "SandboxTerminatedError": "Error",
    "ServiceError": "Error",
    "TimeoutError": "Error",
    "SandboxTimeoutError": "TimeoutError",
}
TRANSIENT = [
    ("modal", "ConnectionError"),
    ("modal", "InternalError"),
    ("modal", "InternalFailure"),
    ("modal", "ResourceExhaustedError"),
    ("modal", "SandboxTerminatedError"),
    ("modal", "ServiceError"),
    ("modal", "TimeoutError"),
    ("builtins", "ConnectionResetError"),
    ("builtins", "TimeoutError"),
]
PERMANENT = ["AuthError", "ImageBuildError", "InvalidError", "NotFoundError"]

Reply = dict[str, Any]


def exception_module() -> types.ModuleType:
    module = types.ModuleType("modal.exception")
    for name, base in EXCEPTIONS.items():
        setattr(module, name, type(name, (getattr(module, base) if base else Exception,), {}))
    return module


class Aio:
    """A Modal call in the `.aio` form that ModalSandbox uses."""

    def __init__(self, call: Callable[..., Awaitable[Any]]) -> None:
        self.aio = call


@dataclass(frozen=True)
class FakeImage:
    tag: str
    entrypoint_commands: list[str] | None = None

    def entrypoint(self, commands: list[str]) -> "FakeImage":
        return dataclasses.replace(self, entrypoint_commands=commands)


@dataclass
class Call:
    key: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


class FakeProcess:
    """One exec: prints its scripted output, runs for `sleep` seconds, then exits."""

    def __init__(self, sandbox: "FakeSandbox", command: tuple[str, ...], reply: Reply) -> None:
        self.command = command
        self.stdin_received = bytearray()
        self.stdin_closed = False
        self._sandbox = sandbox
        self._reply = reply
        self._buffer = bytearray()
        self._exit: int | None = None
        self._done = asyncio.Event()
        self.stdin = types.SimpleNamespace(
            write=self._write, write_eof=self._write_eof, drain=Aio(self._drain)
        )
        self.stdout = self._stream(reply.get("stdout", b""))
        self.stderr = self._stream(reply.get("stderr", b""))
        self.wait = Aio(self._wait)
        self.poll = Aio(self._poll)
        self._task: asyncio.Task[None] | None = None
        if reply.get("ignores_stdin"):
            self._finish()
        else:
            self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        await asyncio.sleep(self._reply.get("sleep", 0))
        self._finish()

    def _finish(self) -> None:
        self._exit = self._reply.get("exit", 0)
        if self._reply.get("stops"):
            self._sandbox.returncode = 137
        self._done.set()

    def kill(self) -> None:
        if self._task is not None and not self._done.is_set():
            self._task.cancel()
            self._exit = 137
            self._done.set()

    def _write(self, data: bytes) -> None:
        if len(self._buffer) + len(data) > STDIN_BUFFER:
            raise BufferError("Buffer size exceed limit. Call drain to flush the buffer.")
        self._buffer += data

    def _write_eof(self) -> None:
        self.stdin_closed = True

    async def _drain(self) -> None:
        if self._done.is_set() and self._reply.get("ignores_stdin"):
            raise self._sandbox.fake.errors.ConflictError("the command has exited")
        self.stdin_received += self._buffer
        self._buffer.clear()

    async def _stream(self, data: bytes) -> AsyncIterator[bytes]:
        if data:
            yield data
        await self._done.wait()

    async def _wait(self) -> int | None:
        await self._done.wait()
        return self._exit

    async def _poll(self) -> int | None:
        return self._exit


class FakeSandbox:
    def __init__(self, fake: "FakeModal", app: str, name: str) -> None:
        self.fake = fake
        self.app = app
        self.name = name
        self.directories: list[str] = []
        self.files: dict[str, bytes] = {}
        self.returncode: int | None = None
        self.processes: list[FakeProcess] = []
        self.wait_until_ready = Aio(self._ready)
        self.filesystem = types.SimpleNamespace(
            make_directory=Aio(self._make_directory), write_bytes=Aio(self._write_bytes)
        )
        self.exec = Aio(self._exec)
        self.poll = Aio(self._poll)
        self.terminate = Aio(self._terminate)

    async def _ready(self, **kwargs: Any) -> None:
        await self.fake.answer("ready", self.name, **kwargs)

    async def _make_directory(self, path: str) -> None:
        await self.fake.answer("mkdir", path)
        self.directories.append(path)

    async def _write_bytes(self, data: bytes, path: str) -> None:
        await self.fake.answer("write", path)
        self.files[path] = data

    async def _exec(self, *command: str, **kwargs: Any) -> FakeProcess:
        if self.returncode is not None:
            raise self.fake.errors.ConflictError("Sandbox already finished")
        reply = self.fake.next_reply(f"exec {command[0]}", *command, **kwargs)
        if "raise" in reply:
            if reply.get("stops"):
                self.returncode = 137
            raise reply["raise"]
        process = FakeProcess(self, command, reply)
        self.processes.append(process)
        return process

    async def _poll(self) -> int | None:
        return self.returncode

    async def _terminate(self, **kwargs: Any) -> None:
        await self.fake.answer("terminate", self.name, **kwargs)
        for process in self.processes:
            process.kill()
        if self.returncode is None:
            self.returncode = 137


@dataclass
class FakeModal:
    """The `modal` package: each call is recorded and answered by the replies set for its key.

    A reply can `raise` an error, `sleep` first, and, for `create`, have `created` the sandbox
    before it raises. An exec reply sets the command's `stdout`, `stderr`, `exit`, and `sleep`,
    whether the sandbox `stops` when it exits, and whether it `ignores_stdin` and exits at once.
    """

    errors: types.ModuleType = field(default_factory=exception_module)
    sandboxes: dict[str, FakeSandbox] = field(default_factory=dict)
    replies: dict[str, list[Reply]] = field(default_factory=dict)
    log: list[Call] = field(default_factory=list)

    def module(self) -> types.ModuleType:
        module = types.ModuleType("modal")
        vars(module).update(
            App=types.SimpleNamespace(lookup=Aio(self._lookup)),
            Image=types.SimpleNamespace(from_registry=FakeImage),
            Sandbox=types.SimpleNamespace(create=Aio(self._create), from_name=Aio(self._from_name)),
            exception=self.errors,
        )
        return module

    def reply(self, key: str, *replies: Reply) -> None:
        """Answer the calls to `key`, such as "create" or "exec python", in order, then the last."""
        self.replies[key] = list(replies)

    def calls(self, key: str) -> list[Call]:
        return [call for call in self.log if call.key == key]

    def sequence(self) -> list[str]:
        return [call.key for call in self.log]

    def running(self) -> set[str]:
        return {name for name, sandbox in self.sandboxes.items() if sandbox.returncode is None}

    def processes(self) -> list[FakeProcess]:
        return [process for sandbox in self.sandboxes.values() for process in sandbox.processes]

    def next_reply(self, key: str, *args: Any, **kwargs: Any) -> Reply:
        self.log.append(Call(key, args, kwargs))
        replies = self.replies.get(key, [{}])
        return replies[min(len(self.calls(key)), len(replies)) - 1]

    async def answer(self, key: str, *args: Any, **kwargs: Any) -> Reply:
        reply = self.next_reply(key, *args, **kwargs)
        await asyncio.sleep(reply.get("sleep", 0))
        if "raise" in reply:
            raise reply["raise"]
        return reply

    async def _lookup(self, name: str, **kwargs: Any) -> types.SimpleNamespace:
        await self.answer("lookup", name, **kwargs)
        return types.SimpleNamespace(name=name)

    async def _create(self, *args: str, **kwargs: Any) -> FakeSandbox:
        reply = self.next_reply("create", *args, **kwargs)
        sandbox = FakeSandbox(self, kwargs["app"].name, kwargs["name"])
        if "raise" not in reply or reply.get("created"):
            self.sandboxes[sandbox.name] = sandbox
        await asyncio.sleep(reply.get("sleep", 0))
        if "raise" in reply:
            raise reply["raise"]
        return sandbox

    async def _from_name(self, app: str, name: str) -> FakeSandbox:
        await self.answer("from_name", app, name)
        sandbox = self.sandboxes.get(name)
        if sandbox is None or sandbox.app != app or sandbox.returncode is not None:
            raise self.errors.NotFoundError(f"no running sandbox {name}")
        return sandbox


@pytest.fixture
def modal(monkeypatch: pytest.MonkeyPatch) -> FakeModal:
    fake = FakeModal()
    monkeypatch.setitem(sys.modules, "modal", fake.module())
    monkeypatch.setitem(sys.modules, "modal.exception", fake.errors)
    return fake


def provider_error(modal: FakeModal, source: str, name: str) -> BaseException:
    namespace = modal.errors if source == "modal" else builtins
    error: BaseException = getattr(namespace, name)(f"{name} from the fake")
    return error


class InstantTimeoutModal(ModalSandbox):
    timeout_grace_s = 0.0


async def test_sandboxes_start_with_networking_blocked_hard_limits_and_nothing_exposed(
    modal: FakeModal,
) -> None:
    job = Job(IMAGE, ["python", "-V"], limits=Limits(cpus=0.5, memory_mb=512))

    await ModalSandbox(lifetime_s=600).run(job)

    [lookup], [create] = modal.calls("lookup"), modal.calls("create")
    options = create.kwargs
    assert (lookup.args, lookup.kwargs) == (("swiftarena-sandbox",), {"create_if_missing": True})
    assert create.args == ("sleep", "infinity")
    assert options["image"] == FakeImage(IMAGE, entrypoint_commands=[])
    assert options["block_network"] is True
    assert (options["cpu"], options["memory"], options["timeout"]) == ((0.5, 0.5), (512, 512), 600)
    exposure = {
        "encrypted_ports",
        "h2_ports",
        "unencrypted_ports",
        "inbound_cidr_allowlist",
        "outbound_cidr_allowlist",
        "outbound_domain_allowlist",
        "outbound_policy",
        "custom_domain",
        "proxy",
        "secrets",
        "env",
        "include_oidc_identity_token",
        "volumes",
        "gpu",
        "pty",
    }
    assert {key for key in exposure if options.get(key)} == set()


async def test_a_job_writes_its_files_runs_its_command_and_terminates_its_sandbox(
    modal: FakeModal,
) -> None:
    modal.reply("exec python", {"exit": 3, "stdout": b"out", "stderr": b"err"})
    files = {"main.py": b"print(1)", "pkg/util.py": b"X = 2"}

    result = await ModalSandbox(retry=RETRY).run(
        Job(IMAGE, ["python", "main.py"], files=files, stdin=b"input")
    )

    assert (result.exit_code, result.stdout, result.stderr) == (3, b"out", b"err")
    [sandbox] = modal.sandboxes.values()
    [process] = sandbox.processes
    [job] = modal.calls("exec python")
    assert sandbox.directories == ["/workspace"]
    assert sandbox.files == {"/workspace/main.py": b"print(1)", "/workspace/pkg/util.py": b"X = 2"}
    assert job.args == ("python", "main.py")
    assert job.kwargs == {"workdir": "/workspace", "text": False}
    assert (bytes(process.stdin_received), process.stdin_closed) == (b"input", True)
    keys = modal.sequence()
    assert keys.index("ready") < keys.index("mkdir") < keys.index("write")
    assert keys.index("write") < keys.index("exec python")
    assert [call.kwargs for call in modal.calls("terminate")] == [{"wait": True}]
    assert modal.running() == set()


async def test_a_job_cannot_fake_an_infrastructure_error_through_stderr(modal: FakeModal) -> None:
    modal.reply("exec python", {"exit": 1, "stderr": b"modal.exception.ServiceError: unavailable"})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert result.exit_code == 1
    assert len(modal.calls("create")) == 1


async def test_a_sandbox_lost_while_the_job_runs_reruns_the_job(modal: FakeModal) -> None:
    modal.reply("exec python", {"exit": 137, "stops": True}, {"stdout": b"ok"})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert (result.exit_code, result.stdout) == (0, b"ok")
    assert len(modal.calls("create")) == 2
    assert modal.running() == set()


async def test_an_exec_that_fails_after_its_sandbox_stopped_reruns_the_job(
    modal: FakeModal,
) -> None:
    finished = modal.errors.ConflictError("Sandbox already finished")
    modal.reply("exec python", {"raise": finished, "stops": True}, {"stdout": b"ok"})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert (result.exit_code, result.stdout) == (0, b"ok")
    assert len(modal.calls("create")) == 2
    assert modal.running() == set()


async def test_an_exec_refused_while_its_sandbox_runs_fails_the_job_once(
    modal: FakeModal,
) -> None:
    modal.reply("exec python", {"raise": modal.errors.InvalidError("bad argument")})

    with pytest.raises(SandboxError) as raised:
        await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    assert len(modal.calls("create")) == 1
    assert modal.running() == set()


@pytest.mark.parametrize(("source", "name"), TRANSIENT)
async def test_a_transient_failure_starting_the_sandbox_is_retried(
    modal: FakeModal, source: str, name: str
) -> None:
    modal.reply("create", {"raise": provider_error(modal, source, name)}, {})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert result.exit_code == 0
    assert len(modal.calls("create")) == 2


@pytest.mark.parametrize("name", PERMANENT)
async def test_a_bad_token_or_image_fails_once_and_leaves_no_sandbox(
    modal: FakeModal, name: str
) -> None:
    modal.reply("create", {"raise": provider_error(modal, "modal", name)})

    with pytest.raises(SandboxError) as raised:
        await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    assert len(modal.calls("create")) == 1
    assert modal.running() == set()


@pytest.mark.parametrize("step", ["create", "ready", "mkdir"])
async def test_a_sandbox_that_started_before_a_failure_is_terminated(
    modal: FakeModal, step: str
) -> None:
    unavailable = modal.errors.ServiceError("unavailable")
    modal.reply(step, {"raise": unavailable, "created": step == "create"}, {})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert result.exit_code == 0
    assert len(modal.sandboxes) == 2
    assert modal.running() == set()


@pytest.mark.parametrize("step", ["create", "exec python"])
async def test_a_cancelled_job_leaves_no_sandbox(modal: FakeModal, step: str) -> None:
    modal.reply(step, {"sleep": 60})
    job = asyncio.create_task(ModalSandbox().run(Job(IMAGE, ["python"])))
    while not modal.calls(step):
        await asyncio.sleep(0.01)

    job.cancel()

    with pytest.raises(asyncio.CancelledError):
        await job
    assert len(modal.sandboxes) == 1
    assert modal.running() == set()


async def test_a_sandbox_that_cannot_be_terminated_fails_the_job_without_a_rerun(
    modal: FakeModal,
) -> None:
    modal.reply("terminate", {"raise": modal.errors.ServiceError("unavailable")})

    with pytest.raises(SandboxError) as raised:
        await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    assert len(modal.calls("create")) == 1


@pytest.mark.parametrize("name", ["NotFoundError", "SandboxTimeoutError"])
async def test_a_sandbox_already_gone_at_teardown_is_not_an_error(
    modal: FakeModal, name: str
) -> None:
    modal.reply("exec python", {"stdout": b"done"})
    modal.reply("terminate", {"raise": provider_error(modal, "modal", name)})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert result.stdout == b"done"


async def test_a_timed_out_job_returns_what_it_printed_and_terminates_its_sandbox(
    modal: FakeModal,
) -> None:
    modal.reply("exec python", {"stdout": b"started", "sleep": 60})

    result = await InstantTimeoutModal().run(Job(IMAGE, ["python"], limits=Limits(timeout_s=0.5)))

    assert result.timed_out
    assert result.stdout == b"started"
    assert result.seconds < 30
    assert modal.running() == set()


async def test_stdin_past_one_modal_write_arrives_whole_and_closed(modal: FakeModal) -> None:
    stdin = bytes(range(256)) * (STDIN_BUFFER // 256 + 4096)

    await ModalSandbox().run(Job(IMAGE, ["python"], stdin=stdin))

    [process] = modal.processes()
    assert process.stdin_received == stdin
    assert process.stdin_closed


async def test_a_command_that_exits_without_reading_stdin_returns_its_result(
    modal: FakeModal,
) -> None:
    modal.reply("exec python", {"exit": 2, "ignores_stdin": True})

    result = await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"], stdin=b"unread"))

    assert result.exit_code == 2
    assert len(modal.calls("create")) == 1


@pytest.mark.parametrize("lifetime_s", [0, MAX_LIFETIME_S + 1])
def test_a_lifetime_outside_modals_range_is_refused(lifetime_s: int) -> None:
    with pytest.raises(ValueError):
        ModalSandbox(lifetime_s=lifetime_s)


def test_spec_rebuilds_the_sandbox_and_its_settings_are_runtime() -> None:
    sandbox = ModalSandbox("judges", lifetime_s=600, max_sessions=2, retry=RetryPolicy(1))

    rebuilt = build(sandbox.spec())

    assert isinstance(rebuilt, ModalSandbox)
    assert rebuilt.spec() == sandbox.spec()
    assert sandbox.spec().fingerprint() == ModalSandbox().spec().fingerprint()


async def test_without_the_modal_extra_a_job_fails_with_the_install_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "modal", None)

    with pytest.raises(SandboxError) as raised:
        await ModalSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    assert "pip install 'swiftarena[modal]'" in str(raised.value)


def test_importing_swiftarena_does_not_import_modal() -> None:
    script = "import swiftarena, swiftarena.sandboxes.modal, sys; print('modal' in sys.modules)"

    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout

    assert loaded.strip() == "False"


def test_the_fake_errors_subclass_each_other_as_modals_do() -> None:
    real = pytest.importorskip("modal.exception")

    def subclasses(module: types.ModuleType) -> set[tuple[str, str]]:
        return {
            (name, base)
            for name in EXCEPTIONS
            for base in EXCEPTIONS
            if issubclass(getattr(module, name), getattr(module, base))
        }

    assert subclasses(real) == subclasses(exception_module())
