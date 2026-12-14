"""DockerSandbox against a real Docker daemon: the sandbox contract plus Docker's own isolation."""

import asyncio
import os
import shutil

import pytest

from swiftannotate.sandboxes import DockerSandbox, Job, Limits
from swiftannotate.sandboxes.docker import LABEL, LOCAL_SOCKET, PIDS_LIMIT
from swiftannotate.testing.contracts import SandboxContract
from swiftannotate.testing.contracts.sandbox import PYTHON_IMAGE, MakeSandbox, OpenSessions

pytestmark = pytest.mark.live

# /var/tmp is world-writable, so only a read-only root refuses the write. A non-root process has
# no effective capabilities anyway, so the bounding set is what shows --cap-drop ALL.
ISOLATION_PROBE = """
import errno, os, pathlib
status = dict(
    line.split(":", 1) for line in pathlib.Path("/proc/self/status").read_text().splitlines()
)
try:
    pathlib.Path("/var/tmp/probe").write_text("x")
    root = "writable"
except OSError as error:
    root = errno.errorcode[error.errno]
try:
    os.kill(1, 0)
    keeper = "signalable"
except PermissionError:
    keeper = "protected"
cgroup = pathlib.Path("/sys/fs/cgroup")
print(os.getuid(), root, status["CapBnd"].strip(), status["NoNewPrivs"].strip(), keeper)
print((cgroup / "pids.max").read_text().strip(), (cgroup / "memory.max").read_text().strip())
"""


@pytest.fixture(scope="module")
def docker_cli() -> str:
    path = shutil.which("docker")
    if path is None:
        if os.environ.get("CI"):
            pytest.fail("the live sandbox suite needs Docker, and CI must provide it")
        pytest.skip("Docker is not installed")
    return path


class TestDockerSandbox(SandboxContract):
    @pytest.fixture
    def connector(self, docker_cli: str) -> MakeSandbox:
        return DockerSandbox

    @pytest.fixture
    def open_sessions(self, docker_cli: str) -> OpenSessions:
        host = os.environ.get("DOCKER_HOST", LOCAL_SOCKET)
        listing = ["--host", host, "ps", "--all", "--filter", f"label={LABEL}"]

        async def containers() -> set[str]:
            process = await asyncio.create_subprocess_exec(
                docker_cli, *listing, "--format", "{{.Names}}", stdout=asyncio.subprocess.PIPE
            )
            stdout, _ = await process.communicate()
            assert process.returncode == 0
            return set(stdout.decode().split())

        return containers


async def test_jobs_run_unprivileged_on_a_read_only_root_and_cannot_stop_the_container(
    docker_cli: str,
) -> None:
    job = Job(PYTHON_IMAGE, ["python", "-c", ISOLATION_PROBE], limits=Limits(memory_mb=256))

    result = await DockerSandbox().run(job)

    assert result.exit_code == 0, result.stderr
    identity, cgroup = result.stdout.decode().splitlines()
    uid, root, capabilities, no_new_privileges, keeper = identity.split()
    assert int(uid) != 0
    assert (root, capabilities, no_new_privileges, keeper) == (
        "EROFS",
        "0000000000000000",
        "1",
        "protected",
    )
    assert cgroup == f"{PIDS_LIMIT} {256 * 1024 * 1024}"
