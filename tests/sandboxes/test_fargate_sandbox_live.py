"""FargateSandbox on a deployed stack: the sandbox contract plus probes of what a task holds.

They run when SWIFTARENA_FARGATE_STACK names a stack deployed from infra/aws/fargate-sandbox.yaml,
with AWS_REGION and credentials allowed by its CallerPolicy output. The `sandbox-fargate` job in
.github/workflows/live.yml provides all three through GitHub's OIDC; elsewhere the tests skip.
"""

import asyncio
import os
from typing import Any

import pytest

from swiftarena.sandboxes import FargateSandbox, Job, Limits
from swiftarena.sandboxes.fargate import JOB_USER, PIDS_LIMIT
from swiftarena.testing.contracts import SandboxContract
from swiftarena.testing.contracts.sandbox import PYTHON_IMAGE, MakeSandbox, OpenSessions

STACK = os.environ.get("SWIFTARENA_FARGATE_STACK", "")
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not STACK, reason="SWIFTARENA_FARGATE_STACK names no deployed stack"),
]

ISOLATION_PROBE = """
import errno, os, pathlib, resource
status = dict(
    line.split(":", 1) for line in pathlib.Path("/proc/self/status").read_text().splitlines()
)
def write(path):
    try:
        pathlib.Path(path).write_text("x")
    except OSError as error:
        return errno.errorcode[error.errno]
    return "writable"
print(os.getuid(), os.getgid(), write("/var/tmp/probe"), write("/swiftarena/stdin"))
print(status["CapBnd"].strip(), resource.getrlimit(resource.RLIMIT_NPROC)[0])
"""
CREDENTIALS_PROBE = """
import os, urllib.request
keys = ("AWS_ACCESS_KEY", "AWS_SECRET", "AWS_SESSION")
print(sorted(name for name in os.environ if "CREDENTIALS" in name or name.startswith(keys)))
try:
    reply = urllib.request.urlopen("http://169.254.170.2/v2/credentials/", timeout=3).read()
except OSError:
    reply = b""
print(b"AccessKeyId" in reply)
"""
DNS_PROBE = """
import ipaddress, socket, sys
def resolve(name):
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(name, 443)})
    except socket.gaierror:
        return "NXDOMAIN"
print(resolve("example.com"))
print(all(ipaddress.ip_address(a) in ipaddress.ip_network("10.86.0.0/16")
          for a in resolve(f"logs.{sys.argv[1]}.amazonaws.com")))
"""


def stack_outputs() -> dict[str, str]:
    import boto3

    stack = boto3.client("cloudformation").describe_stacks(StackName=STACK)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def python(script: str, *args: str, **job: Any) -> Job:
    return Job(PYTHON_IMAGE, ["python", "-c", script, *args], **job)


class TestFargateSandbox(SandboxContract):
    @pytest.fixture
    def connector(self) -> MakeSandbox:
        return lambda: FargateSandbox(STACK)

    @pytest.fixture
    def open_sessions(self) -> OpenSessions:
        import boto3

        ecs = boto3.client("ecs")
        cluster = stack_outputs()["Cluster"]

        async def tasks() -> set[str]:
            listed = await asyncio.to_thread(
                ecs.list_tasks, cluster=cluster, desiredStatus="RUNNING"
            )
            return set(listed["taskArns"])

        return tasks


async def test_the_job_runs_unprivileged_on_read_only_mounts_under_a_process_limit() -> None:
    result = await FargateSandbox(STACK).run(python(ISOLATION_PROBE, limits=Limits(memory_mb=256)))

    assert result.exit_code == 0, result.stderr
    assert result.stdout.decode().split() == [
        *JOB_USER.split(":"),
        "EROFS",
        "EROFS",
        "0000000000000000",
        str(PIDS_LIMIT),
    ]


async def test_the_task_holds_no_aws_credentials() -> None:
    result = await FargateSandbox(STACK).run(python(CREDENTIALS_PROBE))

    assert (result.exit_code, result.stdout) == (0, b"[]\nFalse\n"), result.stderr


async def test_dns_answers_only_amazonaws_names_and_those_with_addresses_in_the_vpc() -> None:
    region = os.environ["AWS_REGION"]

    result = await FargateSandbox(STACK).run(python(DNS_PROBE, region))

    assert (result.exit_code, result.stdout) == (0, b"NXDOMAIN\nTrue\n"), result.stderr


async def test_bytes_and_lines_like_the_relays_frames_come_back_as_the_job_wrote_them() -> None:
    forged = b"stdout 1 AAAA\nstdout 1\nend\n" + bytes(range(256)) + b"x" * 40_000
    written = "b'stdout 1 AAAA\\nstdout 1\\nend\\n' + bytes(range(256)) + b'x' * 40_000"
    script = f"import sys; sys.stdout.buffer.write({written}); sys.stderr.buffer.write(b'\\xff')"

    result = await FargateSandbox(STACK).run(python(script))

    assert (result.exit_code, result.stdout, result.stderr) == (0, forged, b"\xff")
