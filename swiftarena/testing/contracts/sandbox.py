import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from swiftarena.components import build
from swiftarena.errors import SandboxError
from swiftarena.sandboxes.base import Job, Limits, Sandbox

MakeSandbox = Callable[[], Sandbox]
OpenSessions = Callable[[], Awaitable[set[str]]]

PYTHON_IMAGE = (
    "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)
EGRESS_TARGETS = [
    ("tcp", "1.1.1.1", 443),
    ("tcp", "8.8.8.8", 53),
    ("tcp", "2606:4700:4700::1111", 443),
    ("tcp", "169.254.169.254", 80),
    ("tcp", "example.com", 443),
    ("udp", "8.8.8.8", 53),
]
EGRESS_PROBE = """
import socket

def tcp(host, port):
    socket.create_connection((host, port), timeout=3).close()

def udp(host, port):
    # A DNS query for example.com's A record.
    query = bytes.fromhex("1234 0100 0001 0000 0000 0000 07 6578616d706c65 03 636f6d 00 0001 0001")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.sendto(query, (host, port))
        sock.recv(512)

listener = socket.create_server(("127.0.0.1", 0))
tcp(*listener.getsockname())
print("loopback connected")
for kind, host, port in TARGETS:
    try:
        {"tcp": tcp, "udp": udp}[kind](host, port)
    except OSError:
        print(kind, host, "blocked")
    else:
        print(kind, host, "connected")
""".replace("TARGETS", repr(EGRESS_TARGETS))


async def wait_for_new_session(open_sessions: OpenSessions, before: set[str]) -> None:
    deadline = time.monotonic() + 120
    while not await open_sessions() - before:
        if time.monotonic() > deadline:
            raise AssertionError("the job never started a session")
        await asyncio.sleep(0.2)


class SandboxContract:
    """Behavior every `Sandbox` keeps on its real provider; subclass it and override the fixtures.

    The tests run real jobs on `image`, so mark the subclass to keep it out of offline runs.
    """

    image = PYTHON_IMAGE

    @pytest.fixture
    def connector(self) -> MakeSandbox:
        """A function that returns a new sandbox on the provider under test."""
        raise NotImplementedError("override `connector` in the integration's test class")

    @pytest.fixture
    def open_sessions(self) -> OpenSessions:
        """A function that returns the ids of every session the provider still holds."""
        raise NotImplementedError("override `open_sessions` in the integration's test class")

    def python(self, script: str, **job: Any) -> Job:
        return Job(self.image, ["python", "-c", script], **job)

    async def test_a_job_gets_its_files_and_stdin_and_returns_its_output_and_exit_code(
        self, connector: MakeSandbox
    ) -> None:
        script = (
            "import sys\n"
            "print(open('data/in.txt').read() + sys.stdin.read())\n"
            "print('to stderr', file=sys.stderr)\n"
            "sys.exit(3)"
        )

        result = await connector().run(
            self.python(script, files={"data/in.txt": b"file and "}, stdin=b"stdin")
        )

        assert (result.exit_code, result.stdout, result.stderr) == (
            3,
            b"file and stdin\n",
            b"to stderr\n",
        )

    async def test_egress_fails_to_connect_while_loopback_works(
        self, connector: MakeSandbox
    ) -> None:
        result = await connector().run(self.python(EGRESS_PROBE))

        assert result.stdout.decode().splitlines() == [
            "loopback connected",
            *(f"{kind} {host} blocked" for kind, host, _ in EGRESS_TARGETS),
        ], result.stderr
        assert result.exit_code == 0

    async def test_a_job_over_its_memory_limit_is_stopped(self, connector: MakeSandbox) -> None:
        hog = "data = bytearray(1024 * 1024 * 1024)\nprint('survived')"

        result = await connector().run(self.python(hog, limits=Limits(memory_mb=256)))

        assert result.exit_code not in (0, None)
        assert b"survived" not in result.stdout

    async def test_a_job_past_its_timeout_returns_timed_out(self, connector: MakeSandbox) -> None:
        sleeper = self.python("import time; time.sleep(120)", limits=Limits(timeout_s=2))

        result = await connector().run(sleeper)

        assert result.timed_out
        assert result.exit_code is None
        assert result.seconds < 60

    async def test_output_past_output_bytes_is_dropped_while_the_job_runs_on(
        self, connector: MakeSandbox
    ) -> None:
        flood = "import sys\nsys.stdout.write('x' * 5_000_000)\nsys.stderr.write('y' * 5_000_000)"

        result = await connector().run(self.python(flood, limits=Limits(output_bytes=1000)))

        assert (result.exit_code, result.stdout, result.stderr) == (0, b"x" * 1000, b"y" * 1000)

    async def test_nothing_one_job_writes_is_visible_to_the_next(
        self, connector: MakeSandbox
    ) -> None:
        sandbox = connector()
        leave = "for d in ('/workspace', '/tmp'): open(f'{d}/left-behind', 'w').write('x')"
        look = "import os\nprint(os.listdir('/workspace'), os.path.exists('/tmp/left-behind'))"

        left = await sandbox.run(self.python(leave))
        found = await sandbox.run(self.python(look))

        assert left.exit_code == 0, left.stderr
        assert found.stdout == b"[] False\n"

    async def test_a_session_keeps_its_files_between_commands(self, connector: MakeSandbox) -> None:
        sandbox = connector()
        if sandbox.single_command:
            pytest.skip(f"{type(sandbox).__name__} runs one command per session")

        async with sandbox.session(self.image) as session:
            await session.write({"note.txt": b"first"})
            await session.exec(["python", "-c", "open('note.txt', 'a').write(' again')"])
            kept = await session.exec(["python", "-c", "print(open('note.txt').read())"])

        assert kept.stdout == b"first again\n"

    async def test_a_one_command_session_refuses_a_second_command(
        self, connector: MakeSandbox
    ) -> None:
        sandbox = connector()
        if not sandbox.single_command:
            pytest.skip(f"{type(sandbox).__name__} keeps a session warm between commands")

        async with sandbox.session(self.image) as session:
            await session.exec(["python", "-c", "print(1)"])
            with pytest.raises(RuntimeError):
                await session.exec(["python", "-c", "print(2)"])

    async def test_two_open_sessions_share_nothing(self, connector: MakeSandbox) -> None:
        sandbox = connector()

        async with sandbox.session(self.image) as first, sandbox.session(self.image) as second:
            await first.write({"note.txt": b"first"})
            other = await second.exec(["python", "-c", "import os; print(os.listdir())"])
            kept = await first.exec(["python", "-c", "print(open('note.txt').read())"])

        assert other.stdout == b"[]\n"
        assert kept.stdout == b"first\n"

    async def test_no_session_outlives_a_job_that_passes_fails_or_times_out(
        self, connector: MakeSandbox, open_sessions: OpenSessions
    ) -> None:
        sandbox = connector()
        before = await open_sessions()
        unknown_image = self.image.partition("@")[0] + "@sha256:" + "0" * 64

        await sandbox.run(self.python("print('ok')"))
        await sandbox.run(self.python("raise SystemExit(1)"))
        await sandbox.run(self.python("import time; time.sleep(120)", limits=Limits(timeout_s=1)))
        with pytest.raises(SandboxError):
            await sandbox.run(Job(unknown_image, ["python"]))

        assert await open_sessions() - before == set()

    async def test_a_cancelled_job_leaves_no_session(
        self, connector: MakeSandbox, open_sessions: OpenSessions
    ) -> None:
        before = await open_sessions()
        job = asyncio.create_task(connector().run(self.python("import time; time.sleep(120)")))
        await wait_for_new_session(open_sessions, before)

        job.cancel()

        with pytest.raises(asyncio.CancelledError):
            await job
        assert await open_sessions() - before == set()

    async def test_a_session_whose_block_raises_is_destroyed(
        self, connector: MakeSandbox, open_sessions: OpenSessions
    ) -> None:
        before = await open_sessions()

        with pytest.raises(KeyError):
            async with connector().session(self.image) as session:
                await session.exec(["python", "-c", "print(1)"])
                raise KeyError("a bug in the caller")

        assert await open_sessions() - before == set()

    def test_spec_rebuilds_a_sandbox_of_the_same_kind(self, connector: MakeSandbox) -> None:
        sandbox = connector()

        rebuilt = build(sandbox.spec())

        assert type(rebuilt) is type(sandbox)
        assert rebuilt.spec() == sandbox.spec()
