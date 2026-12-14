"""DockerSandbox against a fake `docker` CLI that records each call and answers from a script."""

import io
import itertools
import json
import os
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from swiftannotate.components import build
from swiftannotate.connectors import RetryPolicy
from swiftannotate.errors import SandboxError
from swiftannotate.sandboxes import DockerSandbox, Job, Limits

IMAGE = "python:3.12-slim@sha256:" + "5b" * 32
RETRY = RetryPolicy(max_attempts=3, base_delay=0.0)

FAKE_DOCKER = """#!PYTHON
import json, os, sys, time
from pathlib import Path

state = Path(os.environ["FAKE_DOCKER_STATE"])
args = sys.argv[1:]
command = args[2]
key = command
if command == "exec":
    rest = args[3:]
    name = next(i for i, arg in enumerate(rest) if arg.startswith("swiftannotate-"))
    key = "exec " + rest[name + 1]
stdin = sys.stdin.buffer.read()
log = state / "calls.jsonl"
with log.open("a") as calls:
    calls.write(json.dumps({"key": key, "args": args, "stdin": stdin.hex()}) + "\\n")
replies = json.loads((state / "replies.json").read_text()).get(key, [{}])
count = sum(json.loads(line)["key"] == key for line in log.read_text().splitlines())
reply = replies[min(count, len(replies)) - 1]
sys.stdout.write(reply.get("stdout", ""))
sys.stdout.flush()
sys.stderr.write(reply.get("stderr", ""))
sys.stderr.flush()
time.sleep(reply.get("sleep", 0))
sys.exit(reply.get("exit", 0))
"""


@dataclass
class FakeDocker:
    state: Path

    def reply(self, key: str, *replies: dict[str, Any]) -> None:
        """Answer the calls to `key`, such as "run" or "exec python", in order; repeat the last."""
        path = self.state / "replies.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), key: list(replies)}))

    def calls(self, key: str | None = None) -> list[dict[str, Any]]:
        log = self.state / "calls.jsonl"
        lines = log.read_text().splitlines() if log.exists() else []
        calls = [json.loads(line) for line in lines]
        return [call for call in calls if key in (None, call["key"])]

    def sequence(self) -> list[str]:
        return [call["key"] for call in self.calls()]


@pytest.fixture
def docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir()
    state.mkdir()
    (state / "replies.json").write_text("{}")
    script = bin_dir / "docker"
    script.write_text(FAKE_DOCKER.replace("PYTHON", sys.executable))
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state))
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    return FakeDocker(state)


class InstantTimeoutDocker(DockerSandbox):
    timeout_grace_s = 0.0


def option(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def untar(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        return {
            member.name: archive.extractfile(member).read()  # type: ignore[union-attr]
            for member in archive.getmembers()
        }


async def test_containers_start_unprivileged_with_no_network_and_no_published_ports(
    docker: FakeDocker,
) -> None:
    await DockerSandbox().run(Job(IMAGE, ["python", "-V"], limits=Limits(cpus=0.5, memory_mb=512)))

    [run] = docker.calls("run")
    args = run["args"]
    pairs = set(itertools.pairwise(args))
    assert args[:3] == ["--host", "unix:///var/run/docker.sock", "run"]
    assert {
        ("--network", "none"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
        ("--cpus", "0.5"),
        ("--memory", "512m"),
        ("--memory-swap", "512m"),
    } <= pairs
    assert "--read-only" in args
    assert int(option(args, "--pids-limit")) > 0
    assert any(flag == "--tmpfs" and value.startswith("/workspace:") for flag, value in pairs)
    assert not {"-p", "--publish", "-P", "--publish-all", "--privileged", "--cap-add"} & set(args)
    assert args[-2] == IMAGE
    [job] = docker.calls("exec python")
    job_user, keeper_user = option(job["args"], "--user"), option(args, "--user")
    assert 0 not in {int(job_user.split(":")[0]), int(keeper_user.split(":")[0])}
    assert job_user != keeper_user


async def test_a_job_writes_its_files_runs_its_command_and_removes_its_container(
    docker: FakeDocker,
) -> None:
    docker.reply("exec python", {"exit": 3, "stdout": "out", "stderr": "err"})
    docker.reply("inspect", {"stdout": "true\n"})
    files = {"main.py": b"print(1)", "pkg/util.py": b"X = 2"}

    result = await DockerSandbox(retry=RETRY).run(
        Job(IMAGE, ["python", "main.py"], files=files, stdin=b"input")
    )

    assert (result.exit_code, result.stdout, result.stderr) == (3, b"out", b"err")
    keys = docker.sequence()
    assert (keys[0], keys[-1], keys.count("run")) == ("run", "rm", 1)
    assert keys.index("exec tar") < keys.index("exec python")
    name = option(docker.calls("run")[0]["args"], "--name")
    [write], [job] = docker.calls("exec tar"), docker.calls("exec python")
    [remove] = docker.calls("rm")
    assert name in write["args"]
    assert untar(bytes.fromhex(write["stdin"])) == files
    assert job["args"][-3:] == [name, "python", "main.py"]
    assert bytes.fromhex(job["stdin"]) == b"input"
    assert remove["args"][-1] == name


async def test_a_job_cannot_fake_an_infrastructure_error_through_stderr(
    docker: FakeDocker,
) -> None:
    docker.reply("exec python", {"exit": 1, "stderr": "Cannot connect to the Docker daemon"})
    docker.reply("inspect", {"stdout": "true\n"})

    result = await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert result.exit_code == 1
    assert docker.sequence().count("run") == 1


async def test_a_container_lost_while_the_job_runs_reruns_the_job(docker: FakeDocker) -> None:
    docker.reply("exec python", {"exit": 137}, {"stdout": "ok"})
    docker.reply("inspect", {"exit": 1, "stderr": "Error: No such object: swiftannotate-1"})

    result = await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert (result.exit_code, result.stdout) == (0, b"ok")
    assert docker.sequence().count("run") == 2
    assert docker.sequence().count("rm") == 2


async def test_an_unreachable_daemon_is_retried(docker: FakeDocker) -> None:
    unreachable = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
    docker.reply("run", {"exit": 1, "stderr": unreachable}, {"exit": 0})

    result = await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert result.exit_code == 0
    assert docker.sequence().count("run") == 2


async def test_a_missing_image_fails_once_and_leaves_no_container(docker: FakeDocker) -> None:
    missing = "docker: Error response from daemon: manifest unknown: manifest unknown"
    docker.reply("run", {"exit": 125, "stderr": missing})

    with pytest.raises(SandboxError) as raised:
        await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    [run], [remove] = docker.calls("run"), docker.calls("rm")
    assert remove["args"][-1] == option(run["args"], "--name")


async def test_an_image_without_tar_cannot_receive_files(docker: FakeDocker) -> None:
    no_tar = 'OCI runtime exec failed: exec: "tar": executable file not found in $PATH'
    docker.reply("exec tar", {"exit": 126, "stderr": no_tar})
    docker.reply("inspect", {"stdout": "true\n"})

    with pytest.raises(SandboxError) as raised:
        await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"], files={"a.py": b""}))

    assert not raised.value.retryable
    assert "exec python" not in docker.sequence()
    assert docker.sequence()[-1] == "rm"


async def test_a_container_that_cannot_be_removed_fails_the_job_without_a_rerun(
    docker: FakeDocker,
) -> None:
    docker.reply("rm", {"exit": 1, "stderr": "Cannot connect to the Docker daemon"})

    with pytest.raises(SandboxError) as raised:
        await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))

    assert not raised.value.retryable
    assert docker.sequence().count("run") == 1


async def test_a_timed_out_job_stops_the_cli_and_removes_its_container(
    docker: FakeDocker,
) -> None:
    docker.reply("exec python", {"stdout": "started", "sleep": 60})

    result = await InstantTimeoutDocker().run(Job(IMAGE, ["python"], limits=Limits(timeout_s=0.5)))

    assert result.timed_out
    assert result.stdout == b"started"
    assert result.seconds < 30
    assert docker.sequence()[-1] == "rm"


async def test_every_call_goes_to_the_configured_ssh_host(docker: FakeDocker) -> None:
    await DockerSandbox("ssh://builder@gpu-box").run(Job(IMAGE, ["python"], files={"a": b""}))

    assert {tuple(call["args"][:2]) for call in docker.calls()} == {
        ("--host", "ssh://builder@gpu-box")
    }


async def test_docker_host_in_the_environment_is_pinned_on_every_call(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/user/1000/docker.sock")

    await DockerSandbox().run(Job(IMAGE, ["python"]))

    assert {call["args"][1] for call in docker.calls()} == {"unix:///run/user/1000/docker.sock"}


async def test_a_missing_docker_cli_is_a_sandbox_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(SandboxError):
        await DockerSandbox(retry=RETRY).run(Job(IMAGE, ["python"]))


@pytest.mark.parametrize(
    "host",
    [
        "tcp://10.0.0.5:2375",
        "http://10.0.0.5:2375",
        "10.0.0.5:2375",
        "npipe:////./pipe/docker_engine",
        "ssh://",
        "unix://",
        "",
    ],
)
def test_a_host_that_is_not_a_unix_socket_or_ssh_is_refused(host: str) -> None:
    with pytest.raises(ValueError):
        DockerSandbox(host)


def test_a_tcp_docker_host_in_the_environment_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_HOST", "tcp://10.0.0.5:2376")

    with pytest.raises(ValueError):
        DockerSandbox()


def test_spec_rebuilds_the_sandbox_and_its_host_and_cap_are_runtime() -> None:
    sandbox = DockerSandbox("ssh://builder@gpu-box", max_sessions=2, retry=RetryPolicy(1))

    rebuilt = build(sandbox.spec())

    assert isinstance(rebuilt, DockerSandbox)
    assert rebuilt.spec() == sandbox.spec()
    assert sandbox.spec().fingerprint() == DockerSandbox().spec().fingerprint()
