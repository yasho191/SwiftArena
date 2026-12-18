"""AWS Emulator for the tests marked `emulator`: AWS's local emulator of its APIs, in Docker.

`emulator` builds the pinned image from infra/images/aws-emulator.Dockerfile when it is
missing, and runs it with telemetry off, its port published on loopback only. The emulator
checks every request's signature, like AWS, so `aws` signs with the throwaway credentials it
writes, through boto3's default chain.
"""

import os
import re
import socket
import ssl
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx2
import pytest

from swiftarena.aws import AwsClients, AwsConfig

ROOT = Path(__file__).parents[1]
DOCKERFILE = ROOT / "infra" / "images" / "aws-emulator.Dockerfile"
VERSION = re.search(r"ARG EMULATOR_VERSION=(\S+)", DOCKERFILE.read_text(encoding="utf-8"))
IMAGE = f"swiftarena-aws-emulator:{VERSION[1] if VERSION else 'unknown'}"
MODEL = "anthropic.claude-3-haiku-20240307-v1:0"


@dataclass(frozen=True)
class Emulator:
    endpoint: str
    ca: Path
    credentials: Path

    def tls(self) -> ssl.SSLContext:
        """Trust for the emulator's own certificate, for a client other than boto3."""
        return ssl.create_default_context(cafile=str(self.ca))


def docker(*args: str, timeout: float = 120) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True, timeout=timeout
    ).stdout.strip()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(scope="session")
def emulator(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Emulator]:
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode:
        docker(
            "build", "-q", "-t", IMAGE, "-f", str(DOCKERFILE), str(DOCKERFILE.parent), timeout=900
        )
    home = tmp_path_factory.mktemp("emulator-home")
    port = free_port()
    name = f"swiftarena-emulator-{uuid.uuid4().hex[:8]}"
    docker(
        "run", "-d", "--rm", "--name", name, "--memory=2g", "--memory-swap=2g",
        "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/home/emulator",
        "-v", f"{home}:/home/emulator", "-p", f"127.0.0.1:{port}:{port}",
        IMAGE, "-p", str(port),
    )  # fmt: skip
    state = home / ".aws" / "emulator" / str(port)
    endpoint = f"https://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                if httpx2.get(
                    f"{endpoint}/__admin/health",
                    verify=ssl.create_default_context(cafile=str(state / "ca.pem")),
                ).is_success:
                    break
            except (httpx2.HTTPError, OSError):
                pass
            if time.monotonic() > deadline:
                raise RuntimeError(f"the emulator didn't start: {docker('logs', name)[-2000:]}")
            time.sleep(0.2)
        yield Emulator(endpoint, state / "ca.pem", state / "emulator_credentials")
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True, timeout=60)


@pytest.fixture
def aws(
    emulator: Emulator, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[AwsClients]:
    empty = tmp_path / "config"
    empty.write_text("")
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(emulator.credentials))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(empty))
    monkeypatch.setenv("AWS_CA_BUNDLE", str(emulator.ca))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    with AwsClients(AwsConfig(region="us-east-1", endpoint_url=emulator.endpoint)) as clients:
        yield clients


def unique(prefix: str) -> str:
    """A name no other test uses, for a bucket, table, or queue."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"
