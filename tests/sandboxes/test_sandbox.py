import asyncio
import time
from collections.abc import Mapping, Sequence

import pytest

from swiftarena.components import ComponentSpec, build, spec_of
from swiftarena.connectors import RetryPolicy
from swiftarena.errors import SandboxError, TransientSandboxError
from swiftarena.sandboxes import Job, JobResult, Limits, OutputCapture, Sandbox
from swiftarena.testing import ScriptedResult, ScriptedSandbox

IMAGE = "python:3.12-slim@sha256:" + "5b" * 32


class FailingSandbox(ScriptedSandbox):
    """Raises `error` from one hook."""

    def __init__(self, hook: str, error: Exception) -> None:
        super().__init__([ScriptedResult()])
        self.hook = hook
        self.error = error

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        await super()._write(session, files)
        if self.hook == "write":
            raise self.error

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int:
        if self.hook == "exec":
            raise self.error
        return await super()._exec(session, command, stdin, stdout, stderr)


class LosingSandbox(ScriptedSandbox):
    """Loses the first `losses` sessions while their command runs."""

    def __init__(self, losses: int, retry: RetryPolicy) -> None:
        super().__init__([ScriptedResult(stdout="done")], retry=retry)
        self.losses = losses

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int:
        if self.losses:
            self.losses -= 1
            raise TransientSandboxError("the session was lost")
        return await super()._exec(session, command, stdin, stdout, stderr)


class BootingSandbox(ScriptedSandbox):
    """Boots a machine for each command in `_launch`, so a session runs one command."""

    single_command = True

    def __init__(self, results: Sequence[ScriptedResult], boot_s: float) -> None:
        super().__init__(results)
        self.boot_s = boot_s
        self.started: list[tuple[str, list[str], bytes]] = []

    async def _launch(self, session: str, command: Sequence[str], stdin: bytes) -> None:
        await asyncio.sleep(self.boot_s)
        self.started.append((session, list(command), stdin))


class StoppingSandbox(Sandbox):
    """A provider that stops each command at its timeout itself, after it printed `started`."""

    def __init__(self) -> None:
        super().__init__()
        self.destroyed: list[str] = []

    def spec(self) -> ComponentSpec:
        return spec_of(self)

    async def _create(self, image: str, limits: Limits) -> str:
        return "stopping"

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        pass

    async def _destroy(self, session: str) -> None:
        self.destroyed.append(session)

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int | None:
        stdout.write(b"started")
        return None


class StuckSandbox(ScriptedSandbox):
    """Fails to destroy its sessions in a way that looks transient."""

    async def _destroy(self, session: str) -> None:
        raise TransientSandboxError("the provider is busy")


async def test_a_job_runs_in_a_fresh_session_that_is_destroyed_after() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(exit_code=3, stdout="out", stderr="err")])
    job = Job(IMAGE, ["python", "main.py"], files={"main.py": b"print()"}, stdin=b"in")

    result = await sandbox.run(job)

    assert (result.exit_code, result.stdout, result.stderr) == (3, b"out", b"err")
    assert not result.timed_out
    [session] = sandbox.sessions
    assert session.image == IMAGE
    assert session.files == {"main.py": b"print()"}
    assert session.commands == [(["python", "main.py"], b"in")]
    assert session.destroyed


async def test_output_past_output_bytes_is_dropped() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(stdout="abcdefgh", stderr="123456")])

    result = await sandbox.run(Job(IMAGE, ["python"], limits=Limits(output_bytes=4)))

    assert (result.stdout, result.stderr) == (b"abcd", b"1234")


async def test_a_command_past_its_timeout_returns_timed_out_with_its_output_so_far() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(stdout="started", seconds=30)])
    started = time.monotonic()

    result = await sandbox.run(Job(IMAGE, ["python"], limits=Limits(timeout_s=0.05)))

    assert time.monotonic() - started < 5
    assert result.timed_out
    assert result.exit_code is None
    assert result.stdout == b"started"
    assert 0.05 <= result.seconds < 5
    assert sandbox.sessions[0].destroyed


async def test_a_timeout_raised_inside_a_hook_is_not_a_timed_out_job() -> None:
    sandbox = FailingSandbox("exec", TimeoutError("the provider's client timed out"))

    with pytest.raises(TimeoutError):
        await sandbox.run(Job(IMAGE, ["python"]))

    assert sandbox.sessions[0].destroyed


@pytest.mark.parametrize("hook", ["write", "exec"])
@pytest.mark.parametrize("error", [SandboxError("rejected"), KeyError("a bug")])
async def test_a_failing_hook_destroys_the_session_and_is_not_retried(
    hook: str, error: Exception
) -> None:
    sandbox = FailingSandbox(hook, error)

    with pytest.raises(type(error)):
        await sandbox.run(Job(IMAGE, ["python"], files={"main.py": b""}))

    assert [session.destroyed for session in sandbox.sessions] == [True]


async def test_a_cancelled_job_destroys_its_session() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(seconds=30)])
    task = asyncio.create_task(sandbox.run(Job(IMAGE, ["python"])))
    while not (sandbox.sessions and sandbox.sessions[0].commands):
        await asyncio.sleep(0)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert sandbox.sessions[0].destroyed


async def test_concurrent_jobs_never_hold_more_than_max_sessions() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(seconds=0.02)], max_sessions=2)

    results = await asyncio.gather(*(sandbox.run(Job(IMAGE, ["python"])) for _ in range(6)))

    assert [result.exit_code for result in results] == [0] * 6
    assert sandbox.peak_sessions == 2
    assert all(session.destroyed for session in sandbox.sessions)


def test_one_sandbox_serves_successive_event_loops() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(seconds=0.01)], max_sessions=1)

    async def contended() -> list[JobResult]:
        return await asyncio.gather(*(sandbox.run(Job(IMAGE, ["python"])) for _ in range(3)))

    runs = [asyncio.run(contended()) for _ in range(2)]

    assert [len(results) for results in runs] == [3, 3]
    assert sandbox.peak_sessions == 1


async def test_a_lost_session_reruns_the_whole_job_in_a_new_session() -> None:
    sandbox = LosingSandbox(2, RetryPolicy(max_attempts=3, base_delay=0.0))

    result = await sandbox.run(Job(IMAGE, ["python", "main.py"], files={"main.py": b"run()"}))

    assert result.stdout == b"done"
    assert [session.files for session in sandbox.sessions] == [{"main.py": b"run()"}] * 3
    assert all(session.destroyed for session in sandbox.sessions)


async def test_transient_failures_stop_after_max_attempts() -> None:
    sandbox = LosingSandbox(5, RetryPolicy(max_attempts=2, base_delay=0.0))

    with pytest.raises(TransientSandboxError):
        await sandbox.run(Job(IMAGE, ["python"]))

    assert [session.destroyed for session in sandbox.sessions] == [True, True]


async def test_a_failed_teardown_fails_the_job_without_a_rerun() -> None:
    sandbox = StuckSandbox([ScriptedResult()], retry=RetryPolicy(max_attempts=3, base_delay=0.0))

    with pytest.raises(SandboxError) as raised:
        await sandbox.run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    assert len(sandbox.sessions) == 1


async def test_a_session_keeps_one_sandbox_across_commands_until_its_block_ends() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(stdout="1"), ScriptedResult(stdout="2")])

    async with sandbox.session(IMAGE, Limits(memory_mb=256)) as session:
        await session.write({"proof.lean": b"theorem t : True := trivial"})
        first = await session.exec(["lean", "proof.lean"])
        second = await session.exec(["lean", "proof.lean"])
        destroyed_inside = sandbox.sessions[0].destroyed

    assert (first.stdout, second.stdout) == (b"1", b"2")
    assert not destroyed_inside
    [recorded] = sandbox.sessions
    assert recorded.limits == Limits(memory_mb=256)
    assert len(recorded.commands) == 2
    assert recorded.destroyed


async def test_a_session_is_not_retried() -> None:
    sandbox = LosingSandbox(1, RetryPolicy(max_attempts=3, base_delay=0.0))

    async with sandbox.session(IMAGE) as session:
        with pytest.raises(TransientSandboxError):
            await session.exec(["python"])

    assert len(sandbox.sessions) == 1


async def test_a_session_that_timed_out_refuses_more_commands() -> None:
    sandbox = ScriptedSandbox([ScriptedResult(seconds=30)])

    async with sandbox.session(IMAGE, Limits(timeout_s=0.01)) as session:
        assert (await session.exec(["repl"])).timed_out
        with pytest.raises(RuntimeError):
            await session.exec(["repl"])

    assert sandbox.sessions[0].destroyed


async def test_a_machine_booted_in_launch_counts_against_neither_the_timeout_nor_seconds() -> None:
    sandbox = BootingSandbox([ScriptedResult(exit_code=0, stdout="ok")], boot_s=0.3)

    result = await sandbox.run(Job(IMAGE, ["python"], stdin=b"in", limits=Limits(timeout_s=0.1)))

    assert (result.exit_code, result.stdout) == (0, b"ok")
    assert result.seconds < 0.3
    assert sandbox.started == [("0", ["python"], b"in")]


async def test_a_one_command_session_refuses_a_second_command_and_more_files() -> None:
    sandbox = BootingSandbox([ScriptedResult(stdout="first")], boot_s=0.0)

    async with sandbox.session(IMAGE) as session:
        await session.write({"main.py": b"print()"})
        assert (await session.exec(["python", "main.py"])).stdout == b"first"
        with pytest.raises(RuntimeError, match="one command per session"):
            await session.exec(["python", "main.py"])
        with pytest.raises(RuntimeError, match="one command per session"):
            await session.write({"more.py": b""})

    assert [command for _, command, _ in sandbox.started] == [["python", "main.py"]]
    assert sandbox.sessions[0].destroyed


async def test_a_command_the_provider_stopped_at_its_timeout_is_timed_out_and_spends_it() -> None:
    sandbox = StoppingSandbox()

    async with sandbox.session(IMAGE) as session:
        result = await session.exec(["repl"])
        with pytest.raises(RuntimeError, match="timed out"):
            await session.exec(["repl"])

    assert result.timed_out
    assert result.stdout == b"started"
    assert sandbox.destroyed == ["stopping"]


async def test_a_closed_session_refuses_commands() -> None:
    sandbox = ScriptedSandbox([ScriptedResult()])
    async with sandbox.session(IMAGE) as session:
        pass

    with pytest.raises(RuntimeError):
        await session.exec(["python"])


@pytest.mark.parametrize(
    "image",
    ["python:3.12-slim", "python@sha256:abc", "python:3.12-slim@sha256:" + "A" * 64, ""],
)
async def test_an_image_not_pinned_by_digest_is_refused_before_any_session(image: str) -> None:
    sandbox = ScriptedSandbox([ScriptedResult()])

    with pytest.raises(SandboxError) as raised:
        await sandbox.run(Job(image, ["python"]))

    assert not raised.value.retryable
    assert sandbox.sessions == []


@pytest.mark.parametrize(
    "image",
    [IMAGE, "ghcr.io/org/lean@sha256:" + "0" * 64, "sha256:" + "f" * 64],
    ids=["tag-and-digest", "registry-digest", "local-image-id"],
)
async def test_an_image_pinned_by_digest_runs(image: str) -> None:
    sandbox = ScriptedSandbox([ScriptedResult()])

    assert (await sandbox.run(Job(image, ["python"]))).exit_code == 0


@pytest.mark.parametrize("path", ["../escape", "/etc/passwd", "src/../../escape", "", ".", "a\0b"])
async def test_a_file_path_that_leaves_the_workspace_is_refused(path: str) -> None:
    sandbox = ScriptedSandbox([ScriptedResult()])

    with pytest.raises(SandboxError) as raised:
        await sandbox.run(Job(IMAGE, ["python"], files={"ok.py": b"", path: b"x"}))

    assert not raised.value.retryable
    [session] = sandbox.sessions
    assert (session.files, session.commands, session.destroyed) == ({}, [], True)


async def test_nested_file_paths_are_written() -> None:
    sandbox = ScriptedSandbox([ScriptedResult()])

    await sandbox.run(Job(IMAGE, ["pytest"], files={"src/pkg/mod.py": b"x", "./t.py": b"y"}))

    assert sandbox.sessions[0].files == {"src/pkg/mod.py": b"x", "./t.py": b"y"}


@pytest.mark.parametrize("command", ["python main.py", []], ids=["string", "empty"])
async def test_a_command_must_be_a_list_of_arguments(command: Sequence[str]) -> None:
    sandbox = ScriptedSandbox([ScriptedResult()])

    with pytest.raises(ValueError):
        await sandbox.run(Job(IMAGE, command))

    assert sandbox.sessions[0].destroyed


@pytest.mark.parametrize(
    "limits",
    [{"cpus": 0}, {"memory_mb": 0}, {"timeout_s": -1}, {"output_bytes": -1}],
    ids=lambda limits: next(iter(limits)),
)
def test_limits_must_be_positive(limits: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        Limits(**limits)  # type: ignore[arg-type]


def test_max_sessions_must_be_at_least_one() -> None:
    with pytest.raises(ValueError):
        ScriptedSandbox([ScriptedResult()], max_sessions=0)


def test_spec_rebuilds_a_scripted_sandbox_and_leaves_runtime_out_of_the_fingerprint() -> None:
    results = [ScriptedResult(exit_code=1, stdout="1 failed", seconds=0.5)]
    sandbox = ScriptedSandbox(results, max_sessions=2, retry=RetryPolicy(max_attempts=1))

    rebuilt = build(sandbox.spec())

    assert isinstance(rebuilt, ScriptedSandbox)
    assert rebuilt.results == results
    assert rebuilt.spec() == sandbox.spec()
    assert sandbox.spec().fingerprint() == ScriptedSandbox(results).spec().fingerprint()
    assert sandbox.spec().fingerprint() != ScriptedSandbox([ScriptedResult()]).spec().fingerprint()
