import shutil
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx2
import pytest
from records import engine_task

from swiftarena.api import TaskServer
from swiftarena.artifacts import REPORT_MAX_BYTES, FileArtifactStore
from swiftarena.executors import TaskSpec
from swiftarena.executors.base import SOCKET_NAME, socket_directory

TASK = engine_task()


@pytest.fixture
def run_dir() -> Iterator[Path]:
    # Unix socket paths are short, so keep the directory short too.
    directory = Path(tempfile.mkdtemp(prefix="sa-", dir="/tmp"))
    yield directory
    shutil.rmtree(directory)


@pytest.fixture
async def served(run_dir: Path) -> AsyncIterator[TaskServer]:
    async with TaskServer(TASK, FileArtifactStore(run_dir / "store"), run_dir) as server:
        yield server


def client(run_dir: Path, task: TaskSpec = TASK, pod: str = "evaluator") -> httpx2.AsyncClient:
    socket = socket_directory(run_dir, task, pod) / SOCKET_NAME
    transport = httpx2.AsyncHTTPTransport(uds=str(socket))
    return httpx2.AsyncClient(transport=transport, base_url="http://swiftarena")


def put(name: str, epoch: int = 1) -> str:
    return f"/v1/tasks/{TASK.key.task}/objects/{name}?epoch={epoch}"


async def test_a_trusted_pod_reads_its_task(served: TaskServer, run_dir: Path) -> None:
    async with client(run_dir) as http:
        response = await http.get(f"/v1/tasks/{TASK.key.task}")

    assert response.status_code == 200
    assert TaskSpec.model_validate(response.json()) == TASK


def test_only_trusted_pods_get_a_socket(served: TaskServer, run_dir: Path) -> None:
    assert (socket_directory(run_dir, TASK, "evaluator") / SOCKET_NAME).is_socket()
    assert not socket_directory(run_dir, TASK, "engine").exists()


async def test_the_report_lands_under_the_tasks_key_once(served: TaskServer, run_dir: Path) -> None:
    async with client(run_dir) as http:
        first = await http.put(put("report.json"), content=b'{"verdict": "pass"}')
        again = await http.put(put("report.json"), content=b'{"verdict": "fail"}')

    assert (first.status_code, again.status_code) == (201, 412)
    assert served.written == [TASK.key.report()]
    store = served.store
    assert isinstance(store, FileArtifactStore)
    assert (store.root / TASK.key.report()).read_bytes() == b'{"verdict": "pass"}'


async def test_evidence_lands_under_the_evidence_prefix(served: TaskServer, run_dir: Path) -> None:
    async with client(run_dir) as http:
        response = await http.put(put("samples.jsonl"), content=b"{}\n" * 1000)

    assert response.status_code == 201
    assert served.written == [TASK.key.evidence("samples.jsonl")]


@pytest.mark.parametrize(
    ("url", "status"),
    [
        (put("report.json", epoch=2), 409),
        (put("report.json").replace("epoch=1", ""), 422),
        (put("..%2Fescape"), 404),
        (put(".hidden"), 400),
        (put("report.json").replace(TASK.key.task, "f" * 64), 403),
        ("/v1/campaigns", 404),
    ],
    ids=["stale-epoch", "no-epoch", "escape", "hidden", "other-task", "route"],
)
async def test_bad_uploads_are_refused(
    served: TaskServer, run_dir: Path, url: str, status: int
) -> None:
    async with client(run_dir) as http:
        response = await http.put(url, content=b"{}")

    assert response.status_code == status
    assert served.written == []


async def test_a_report_past_the_cap_is_refused_before_its_body(
    served: TaskServer, run_dir: Path
) -> None:
    async with client(run_dir) as http:
        response = await http.put(put("report.json"), content=b"x" * (REPORT_MAX_BYTES + 1))

    assert response.status_code == 413
    assert served.written == []


async def test_the_socket_is_gone_after_the_server_closes(run_dir: Path) -> None:
    async with TaskServer(TASK, FileArtifactStore(run_dir / "store"), run_dir):
        pass

    async with client(run_dir) as http:
        with pytest.raises(httpx2.ConnectError):
            await http.get(f"/v1/tasks/{TASK.key.task}")


async def test_a_long_run_dir_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="shorter run_dir"):
        async with TaskServer(TASK, FileArtifactStore(tmp_path / "store"), tmp_path / ("x" * 100)):
            pass
