import json
from pathlib import Path

import pytest
from records import engine_task, golden_tasks

from swiftarena.components import build
from swiftarena.errors import ManifestError, TaskError
from swiftarena.harness.executors import Container, TaskSpec
from swiftarena.harness.executors.docker import DockerExecutor

GOLDEN = Path(__file__).parent / "golden" / "docker"
EXECUTOR = DockerExecutor("/srv/swiftarena/run", data_dir="/srv/swiftarena/data")


@pytest.mark.parametrize("name", sorted(golden_tasks()))
def test_manifests_match_the_golden_files(name: str) -> None:
    rendered = EXECUTOR.render(golden_tasks()[name])

    expected = {path.name: path.read_text(encoding="utf-8") for path in (GOLDEN / name).iterdir()}
    assert rendered == expected


def test_the_engine_and_evaluator_share_only_an_internal_network() -> None:
    facts = EXECUTOR._pods(EXECUTOR.render(engine_task()))

    assert (facts["engine"].egress, facts["engine"].peers) == (False, frozenset({"evaluator"}))
    assert (facts["evaluator"].egress, facts["evaluator"].api) == (False, True)
    assert facts["engine"].api is False


def test_a_kernel_container_has_no_network_and_reads_its_task_file() -> None:
    rendered = EXECUTOR.render(golden_tasks()["kernel"])
    options = json.loads(rendered["kernel.json"])["options"]

    assert options[options.index("--network") : options.index("--network") + 2] == [
        "--network",
        "none",
    ]
    assert any(option.endswith("dst=/task/task.json,readonly") for option in options)


def test_a_network_that_gives_the_host_an_address_counts_as_egress() -> None:
    manifests = dict(EXECUTOR._render(engine_task()))
    network = json.loads(manifests["network.json"])
    network["options"] = {}
    manifests["network.json"] = json.dumps(network)

    facts = EXECUTOR._pods(manifests)

    assert facts["engine"].egress and facts["evaluator"].egress


class Tampered(DockerExecutor):
    def __init__(self, *extra: str) -> None:
        super().__init__("/srv/swiftarena/run")
        self.extra = list(extra)

    def _render(self, task: TaskSpec) -> dict[str, str]:
        manifests = dict(super()._render(task))
        engine = json.loads(manifests["engine.json"])
        engine["options"] += self.extra
        manifests["engine.json"] = json.dumps(engine)
        return manifests


@pytest.mark.parametrize(
    ("extra", "rule"),
    [
        (["--network", "bridge"], "engine: has egress"),
        (["--network", "host"], "engine: has egress"),
        (["--user", "0"], "engine: runs as root"),
        (["--privileged"], "engine: is privileged"),
        (["--cap-add", "SYS_ADMIN"], "engine: keeps Linux capabilities"),
        (["--security-opt", "seccomp=unconfined"], "engine: runs without a seccomp profile"),
        (["--env=AWS_ACCESS_KEY_ID=x"], "engine: has an AWS role"),
        (
            ["--mount=type=bind,src=/home/me/.aws,dst=/root/.aws,readonly"],
            "engine: has an AWS role",
        ),
        (
            ["--mount=type=bind,src=/srv/swiftarena/run/x,dst=/run/swiftarena"],
            "engine: reaches the API",
        ),
    ],
    ids=[
        "bridge",
        "host",
        "root",
        "privileged",
        "cap-add",
        "seccomp",
        "aws-env",
        "aws-mount",
        "api",
    ],
)
def test_the_template_reads_the_real_flags_back(extra: list[str], rule: str) -> None:
    with pytest.raises(ManifestError, match=rule):
        Tampered(*extra).render(engine_task())


@pytest.mark.parametrize("subpath", ["../etc", "/etc/passwd", "weights/../../etc"])
def test_a_data_mount_stays_inside_the_data_volume(subpath: str) -> None:
    pods = dict(engine_task().pods)
    pods["engine"] = pods["engine"].model_copy(update={"data": {"/data/model": subpath}})

    with pytest.raises(TaskError, match="inside the data volume"):
        EXECUTOR.render(engine_task(pods=pods))


def test_research_sessions_wait_for_their_step() -> None:
    session = TaskSpec(
        key=engine_task().key.model_copy(update={"stage": "session"}),
        kind="session",
        attempt=1,
        pods={"researcher": Container(image=engine_task().pods["engine"].image, command=["agent"])},
        deadline_s=60,
    )

    with pytest.raises(TaskError, match=r"H\.8"):
        EXECUTOR.render(session)


def test_a_tcp_docker_host_is_refused() -> None:
    with pytest.raises(ValueError, match="never an open TCP port"):
        DockerExecutor("/tmp/run", docker_host="tcp://10.0.0.1:2375")


def test_the_spec_rebuilds_the_executor() -> None:
    rebuilt = build(EXECUTOR.spec(), registry_only=True)

    assert isinstance(rebuilt, DockerExecutor)
    assert rebuilt.spec() == EXECUTOR.spec()
