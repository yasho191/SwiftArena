"""DockerExecutor on the real Docker daemon: the contract, isolation probes, and one GPU stage.

Run with `pytest -m live tests/harness/executors`. The GPU tests also carry `gpu` and need the
NVIDIA Container Toolkit; the vLLM test needs `SWIFTARENA_LIVE_WEIGHTS`, a directory holding
Qwen/Qwen3-0.6B, and writes its timing to the log.
"""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from records import TARGET

from swiftarena.harness.api import TaskServer
from swiftarena.harness.artifacts import FileArtifactStore
from swiftarena.harness.executors import Container, Executor, Observation, TaskSpec
from swiftarena.harness.executors.docker import DockerExecutor
from swiftarena.harness.frame import frame_report
from swiftarena.harness.model import ReportKey
from swiftarena.harness.testing.contracts import ExecutorContract
from swiftarena.harness.testing.contracts.executor import (
    RUNNER_REPORT,
    Attempts,
    MakeExecutor,
    Run,
)
from swiftarena.serving.compose import ENGINES
from swiftarena.testing.contracts.sandbox import EGRESS_PROBE, PYTHON_IMAGE

pytestmark = pytest.mark.live
logger = logging.getLogger("swiftarena")
ROOT = Path(__file__).parents[3]
VLLM_IMAGE = ENGINES["vllm"].image
FINISHED = {"succeeded", "failed"}


@pytest.fixture(scope="session")
def worker_image(tmp_path_factory: pytest.TempPathFactory) -> str:
    """The worker image, built from the current source and pinned by its image id."""
    wheels = tmp_path_factory.mktemp("wheel")
    subprocess.run(
        ["pip", "wheel", "--quiet", "--no-deps", str(ROOT), "-w", str(wheels)], check=True
    )
    built = subprocess.run(
        [
            "docker",
            "build",
            "--quiet",
            "-f",
            str(ROOT / "infra/images/worker.Dockerfile"),
            str(wheels),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return built.stdout.strip()


@pytest.fixture
def run_dir() -> Iterator[Path]:
    # Unix socket paths are short, so keep the directory short too.
    directory = Path(tempfile.mkdtemp(prefix="sa-", dir="/tmp"))
    yield directory
    shutil.rmtree(directory, ignore_errors=True)


def task(
    stage: str, kind: str, pods: dict[str, Container], epoch: int = 1, **secret: object
) -> TaskSpec:
    key = ReportKey.model_validate(
        {
            "campaign": "cmp-01JF0000000000000000000000",
            "experiment": "campaign",
            "target": TARGET,
            "stage": stage,
            "task": os.urandom(32).hex(),
            "epoch": epoch,
        }
    )
    return TaskSpec.model_validate(
        {"key": key, "kind": kind, "attempt": 1, "pods": pods, "deadline_s": 600, "secret": secret}
    )


def http_engine(command: list[str] | None = None, devices: int = 0) -> Container:
    serve = ["python", "-m", "http.server", "8000", "--directory", "/tmp"]
    return Container(image=PYTHON_IMAGE, command=command or serve, devices=devices)


def evaluator(worker_image: str) -> Container:
    return Container(image=worker_image, command=["worker", "run", "TASK", "--role", "evaluator"])


def with_task_id(spec: TaskSpec) -> TaskSpec:
    """Put the task's own id into its worker commands, which the spec can't know beforehand."""
    pods = {
        pod: container.model_copy(
            update={
                "command": [spec.key.task if part == "TASK" else part for part in container.command]
            }
        )
        for pod, container in spec.pods.items()
    }
    return spec.model_copy(update={"pods": pods})


async def finish(executor: Executor, spec: TaskSpec, timeout_s: float = 900) -> Observation:
    deadline = time.monotonic() + timeout_s
    while True:
        observation = await executor.observe(spec.key.task, spec.attempt)
        if observation.phase in FINISHED:
            return observation
        if time.monotonic() > deadline:
            raise AssertionError(f"{spec.name} is still {observation.phase}")
        await asyncio.sleep(0.5)


async def logs(executor: Executor, spec: TaskSpec, pod: str) -> str:
    chunks = [
        chunk async for chunk in executor.logs(spec.key.task, spec.attempt, pod, follow=False)
    ]
    return b"".join(chunks).decode()


class TestDockerExecutor(ExecutorContract):
    @pytest.fixture
    def connector(self, run_dir: Path) -> MakeExecutor:
        return lambda: DockerExecutor(run_dir)

    @pytest.fixture
    def engine_task(self, worker_image: str) -> TaskSpec:
        pods = {"engine": http_engine(), "evaluator": evaluator(worker_image)}
        return with_task_id(task("aa", "aa", pods, evaluator={"ready_path": "/"}))

    @pytest.fixture
    def kernel_task(self) -> TaskSpec:
        line = frame_report(RUNNER_REPORT).decode().strip()
        command = ["python", "-c", f"print('kernel noise'); print({line!r})"]
        return task("kernel", "kernel", {"kernel": Container(image=PYTHON_IMAGE, command=command)})

    @pytest.fixture
    def run(self, run_dir: Path) -> Run:
        async def run(executor: Executor, spec: TaskSpec) -> Observation:
            async with TaskServer(spec, FileArtifactStore(run_dir / "store"), run_dir):
                await executor.launch(spec)
                return await finish(executor, spec)

        return run

    @pytest.fixture
    def attempts(self) -> Attempts:
        async def attempts(spec: TaskSpec) -> int:
            listed = subprocess.run(
                [
                    "docker",
                    "container",
                    "ls",
                    "--all",
                    "--quiet",
                    "--filter",
                    f"label=swiftarena.attempt={spec.name}",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.split()
            networks = subprocess.run(
                ["docker", "network", "ls", "--quiet", "--filter", f"name=^{spec.name}$"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.split()
            return 1 if listed or networks else 0

        return attempts


def host_gateway_probe() -> str:
    """The sandbox egress probe, plus the host's own address on the container's network."""
    gateway = (
        "import socket\n"
        "own = socket.gethostbyname(socket.gethostname())\n"
        "gateway = own.rsplit('.', 1)[0] + '.1'\n"
        "for port in (22, 80, 443, 2375):\n"
        "    try:\n"
        "        socket.create_connection((gateway, port), timeout=3).close()\n"
        "    except OSError:\n"
        "        print('tcp', gateway, port, 'blocked')\n"
        "    else:\n"
        "        print('tcp', gateway, port, 'connected')\n"
    )
    return EGRESS_PROBE + "\n" + gateway


async def test_an_engine_container_has_no_egress_and_cannot_reach_the_host(
    run_dir: Path, worker_image: str
) -> None:
    executor = DockerExecutor(run_dir)
    probe = ["python", "-c", host_gateway_probe()]
    spec = with_task_id(
        task(
            "aa",
            "aa",
            {"engine": http_engine(probe), "evaluator": evaluator(worker_image)},
            evaluator={"ready_path": "/", "ready_timeout_s": 5},
        )
    )
    try:
        async with TaskServer(spec, FileArtifactStore(run_dir / "store"), run_dir):
            await executor.launch(spec)
            await finish(executor, spec)
        output = await logs(executor, spec, "engine")
    finally:
        await executor.delete(spec.key.task, spec.attempt)

    logger.info("engine egress probe:\n%s", output)
    results = [line for line in output.splitlines() if line.endswith(("blocked", "connected"))]
    assert "loopback connected" in output
    assert len(results) >= 8
    assert [line for line in results if line.endswith("connected")] == ["loopback connected"]


async def test_an_engine_accepts_only_its_own_evaluator(run_dir: Path, worker_image: str) -> None:
    executor = DockerExecutor(run_dir)
    target = with_task_id(
        task(
            "aa",
            "aa",
            {"engine": http_engine(), "evaluator": evaluator(worker_image)},
            evaluator={"ready_path": "/"},
        )
    )
    try:
        async with TaskServer(target, FileArtifactStore(run_dir / "store"), run_dir):
            await executor.launch(target)
            assert (await finish(executor, target)).phase == "succeeded"
            address = subprocess.run(
                [
                    "docker",
                    "container",
                    "inspect",
                    "--format",
                    "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                    f"{target.name}-engine",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            reach = (
                "import socket\n"
                f"try:\n    socket.create_connection(({address!r}, 8000), timeout=3).close()\n"
                "    print('connected')\n"
                "except OSError:\n    print('blocked')\n"
            )
            stranger = task(
                "aa",
                "aa",
                {
                    "engine": http_engine(["python", "-c", reach]),
                    "evaluator": Container(image=PYTHON_IMAGE, command=["python", "-c", reach]),
                },
            )
            async with TaskServer(stranger, FileArtifactStore(run_dir / "store"), run_dir):
                await executor.launch(stranger)
                await finish(executor, stranger)
            seen = {
                pod: (await logs(executor, stranger, pod)).strip()
                for pod in ("engine", "evaluator")
            }
            await executor.delete(stranger.key.task, stranger.attempt)
    finally:
        await executor.delete(target.key.task, target.attempt)

    assert address
    assert seen == {"engine": "blocked", "evaluator": "blocked"}


def host_gpus() -> list[str]:
    try:
        listed = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        return []
    return [line for line in listed.stdout.splitlines() if line.startswith("GPU ")]


GPUS = host_gpus()
gpu = pytest.mark.skipif(not GPUS, reason="needs an NVIDIA GPU and the NVIDIA Container Toolkit")


@pytest.mark.gpu
@gpu
async def test_an_engine_container_sees_exactly_its_one_device(
    run_dir: Path, worker_image: str
) -> None:
    executor = DockerExecutor(run_dir, devices=[str(n) for n in range(len(GPUS))])
    spec = with_task_id(
        task(
            "aa",
            "aa",
            {
                "engine": http_engine(["nvidia-smi", "-L"], devices=1),
                "evaluator": evaluator(worker_image),
            },
            evaluator={"ready_path": "/", "ready_timeout_s": 5},
        )
    )
    try:
        async with TaskServer(spec, FileArtifactStore(run_dir / "store"), run_dir):
            await executor.launch(spec)
            await finish(executor, spec)
        seen = (await logs(executor, spec, "engine")).splitlines()
        held = subprocess.run(
            [
                "docker",
                "container",
                "inspect",
                "--format",
                '{{index .Config.Labels "swiftarena.devices"}}',
                f"{spec.name}-engine",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    finally:
        await executor.delete(spec.key.task, spec.attempt)

    assert len(seen) == 1
    assert seen[0].split("(UUID")[1] == GPUS[int(held)].split("(UUID")[1]


@pytest.fixture
def weights() -> Path:
    path = os.environ.get("SWIFTARENA_LIVE_WEIGHTS")
    if not path:
        pytest.skip("set SWIFTARENA_LIVE_WEIGHTS to a directory holding Qwen/Qwen3-0.6B")
    return Path(path)


@pytest.mark.gpu
@gpu
async def test_a_vllm_engine_and_its_evaluator_report_into_the_store(
    run_dir: Path, worker_image: str, weights: Path
) -> None:
    executor = DockerExecutor(
        run_dir, data_dir=weights.parent, devices=[str(n) for n in range(len(GPUS))]
    )
    engine = Container(
        image=VLLM_IMAGE,
        command=[
            "/data/model",
            "--port",
            "8000",
            "--served-model-name",
            "qwen3-0.6b",
            "--max-model-len",
            "4096",
            "--gpu-memory-utilization",
            "0.5",
        ],
        env={"HF_HUB_OFFLINE": "1", "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1"},
        devices=1,
        cpus=8,
        memory_mb=32768,
        shm_mb=4096,
        data={"/data/model": weights.name},
    )
    spec = with_task_id(
        task(
            "aa",
            "aa",
            {"engine": engine, "evaluator": evaluator(worker_image)},
            evaluator={"ready_path": "/v1/models", "ready_timeout_s": 600},
        )
    )
    store_root = run_dir / "store"
    try:
        async with TaskServer(spec, FileArtifactStore(store_root), run_dir) as server:
            await executor.launch(spec)
            observation = await finish(executor, spec)
        engine_log = await logs(executor, spec, "engine")
    finally:
        await executor.delete(spec.key.task, spec.attempt)

    assert observation.phase == "succeeded", engine_log[-4000:]
    assert server.written == [spec.key.report()]
    later = FileArtifactStore(store_root)
    assert [key async for key in later.keys("campaigns/")] == [spec.key.report()]
    report = json.loads(b"".join([chunk async for chunk in later.read(spec.key.report())]))
    logger.info(
        "engine start to the evaluator's first answer: %ss", report["summary"]["engine_ready_s"]
    )
    assert report["verdict"] == "pass", engine_log[-4000:]
