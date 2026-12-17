"""The task routes on Unix sockets, one per trusted pod, served while the context is open."""

import asyncio
import contextlib
import os
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType

import uvicorn

from swiftarena.harness.api.tasks import task_app
from swiftarena.harness.artifacts.base import ArtifactStore
from swiftarena.harness.executors.base import PODS, TaskSpec

SOCKET_NAME = "api.sock"
_MAX_SOCKET_PATH = 107


def socket_directory(run_dir: Path, task: TaskSpec, pod: str) -> Path:
    """The directory that holds one pod's socket and is mounted into that pod alone."""
    return run_dir / task.name / pod


class TaskServer:
    """Serves `task`'s routes on `<run_dir>/<task name>/<pod>/api.sock` for each trusted pod."""

    def __init__(self, task: TaskSpec, store: ArtifactStore, run_dir: str | Path) -> None:
        self.task = task
        self.store = store
        self.run_dir = Path(run_dir)
        self.written: list[str] = []
        self._servers: list[tuple[uvicorn.Server, asyncio.Task[None]]] = []

    @property
    def pods(self) -> Sequence[str]:
        return [pod for pod, pod_class in PODS[self.task.kind].items() if pod_class != "candidate"]

    async def __aenter__(self) -> "TaskServer":
        try:
            for pod in self.pods:
                await self._start(pod)
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def _start(self, pod: str) -> None:
        directory = socket_directory(self.run_dir, self.task, pod)
        path = directory / SOCKET_NAME
        if len(os.fsencode(path)) > _MAX_SOCKET_PATH:
            raise ValueError(
                f"{path} is longer than a Unix socket path may be; use a shorter run_dir"
            )
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o755)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        app = task_app(self.task, self.store)
        app.state.written = self.written
        config = uvicorn.Config(
            app, uds=str(path), lifespan="off", log_config=None, access_log=False
        )
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve())
        self._servers.append((server, serving))
        while not server.started:
            if serving.done():
                serving.result()
                raise RuntimeError(f"the task API on {path} stopped before it started")
            await asyncio.sleep(0.01)
        # Containers run as another unprivileged user, who must be able to connect.
        path.chmod(0o666)

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        for server, _ in self._servers:
            server.should_exit = True
        for _, serving in self._servers:
            await serving
        self._servers.clear()
