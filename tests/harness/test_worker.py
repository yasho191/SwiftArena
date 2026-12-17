import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from records import engine_task, kernel_task

from swiftarena.api import TaskServer
from swiftarena.harness.artifacts import MemoryArtifactStore
from swiftarena.harness.executors import TaskSpec
from swiftarena.harness.executors.base import SOCKET_NAME, socket_directory
from swiftarena.harness.frame import read_frame
from swiftarena.harness.worker import evaluator, runner


@pytest.fixture
def run_dir() -> Iterator[Path]:
    directory = Path(tempfile.mkdtemp(prefix="sa-", dir="/tmp"))
    yield directory
    shutil.rmtree(directory)


def write_task(tmp_path: Path, task: TaskSpec, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "task.json"
    path.write_text(task.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("SWIFTARENA_TASK_FILE", str(path))


def with_secret(task: TaskSpec, **secret: object) -> TaskSpec:
    return task.model_copy(update={"secret": secret})


def test_the_runner_prints_one_framed_report_and_keeps_the_kernels_output_in_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfdbinary: pytest.CaptureFixture[bytes]
) -> None:
    script = "import sys; print('kernel noise'); print('SWIFTARENA-REPORT 1 x y'); sys.exit(3)"
    task = with_secret(kernel_task(), kernel={"command": [sys.executable, "-c", script]})
    write_task(tmp_path, task, monkeypatch)

    assert runner(task.key.task, scratch=tmp_path / "scratch") == 0

    report = json.loads(read_frame(capfdbinary.readouterr().out))
    assert (report["exit_code"], report["epoch"]) == (3, 1)
    assert b"kernel noise" in (tmp_path / "scratch" / "stdout.log").read_bytes()


def test_the_runner_refuses_another_tasks_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_task(tmp_path, with_secret(kernel_task(), kernel={"command": ["true"]}), monkeypatch)

    with pytest.raises(SystemExit, match="not"):
        runner("f" * 64, scratch=tmp_path)


def test_the_engine_role_becomes_the_engine_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = "import os; print(os.environ['ENGINE_FLAG'], os.getpid())"
    task = with_secret(
        engine_task(),
        engine={"command": [sys.executable, "-c", script], "env": {"ENGINE_FLAG": "on"}},
    )
    write_task(tmp_path, task, monkeypatch)
    worker = [sys.executable, "-m", "swiftarena.harness.cli", "worker", "run", task.key.task]

    probe = subprocess.Popen([*worker, "--role", "engine"], stdout=subprocess.PIPE, text=True)
    output, _ = probe.communicate(timeout=60)

    assert output.split() == ["on", str(probe.pid)]


class Engine:
    """A loopback HTTP server that answers 503 until it is ready."""

    def __init__(self, ready_after: int) -> None:
        self.ready_after = ready_after
        self.requests = 0

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        self.requests += 1
        status = b"200 OK" if self.requests > self.ready_after else b"503 Service Unavailable"
        writer.write(
            b"HTTP/1.1 " + status + b"\r\ncontent-length: 2\r\nconnection: close\r\n\r\n{}"
        )
        await writer.drain()
        writer.close()


@pytest.fixture
async def engine_url(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Engine]:
    engine = Engine(ready_after=2)
    server = await asyncio.start_server(engine.serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("SWIFTARENA_ENGINE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr("swiftarena.harness.worker._POLL_S", 0.01)
    yield engine
    server.close()


async def run_evaluator(
    task: TaskSpec, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, MemoryArtifactStore]:
    store = MemoryArtifactStore()
    socket = socket_directory(run_dir, task, "evaluator") / SOCKET_NAME
    monkeypatch.setenv("SWIFTARENA_API_SOCKET", str(socket))
    async with TaskServer(task, store, run_dir):
        code = await evaluator(task.key.task)
    return code, store


async def test_the_evaluator_uploads_its_report_once_the_engine_answers(
    engine_url: Engine, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = engine_task()

    code, store = await run_evaluator(task, run_dir, monkeypatch)

    report = json.loads(store.objects[task.key.report()])
    assert code == 0
    assert (report["verdict"], report["rule"]) == ("pass", None)
    assert report["summary"]["engine_ready_s"] > 0
    assert engine_url.requests == 3


async def test_an_engine_that_never_answers_fails_with_its_rule(
    engine_url: Engine, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine_url.ready_after = 10**9
    task = with_secret(engine_task(), evaluator={"ready_timeout_s": 0.2})

    code, store = await run_evaluator(task, run_dir, monkeypatch)

    report = json.loads(store.objects[task.key.report()])
    assert code == 0
    assert (report["verdict"], report["rule"]) == ("fail", "engine.unready")
