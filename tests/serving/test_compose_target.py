import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlsplit

import httpx2
import pytest
import yaml

from swiftannotate.backends import Provider
from swiftannotate.components import build
from swiftannotate.serving import DeployError, Engine, GateError, ModelEntry, load_models
from swiftannotate.serving.compose import ENGINES, ComposeTarget
from swiftannotate.testing.contracts import DeployTargetContract
from swiftannotate.testing.contracts.target import MakeTarget
from swiftannotate.testing.serving import ScriptedBench, ScriptedEngine

INFRA = Path(__file__).parents[2] / "infra"
GOLDEN = Path(__file__).parent / "golden" / "compose"
MODELS = load_models(INFRA / "models.yaml")
KEYED = sorted(name for name, model in MODELS.items() if ENGINES[model.engine].api_key_env)

FAKE_DOCKER = """#!{python}
import json, os, sys

arguments = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    stdin, key = sys.stdin.read(), "VLLM_API_KEY" in os.environ
    log.write(json.dumps({{"arguments": arguments, "stdin": stdin, "key": key}}) + "\\n")
if arguments[5] == os.environ.get("FAKE_DOCKER_FAILS"):
    sys.exit("compose failed on purpose")
if arguments[5] == "port":
    print("127.0.0.1:" + arguments[-1])
"""

DockerCalls = Callable[[], list[dict[str, Any]]]


def services_of(model: ModelEntry, target: ComposeTarget | None = None) -> dict[str, Any]:
    document = yaml.safe_load((target or ComposeTarget()).render(model)["compose.yaml"])
    services: dict[str, Any] = document["services"]
    return services


def test_every_entry_has_golden_files_and_no_golden_is_stale() -> None:
    assert {path.name for path in GOLDEN.iterdir()} == set(MODELS)


@pytest.mark.parametrize("name", sorted(MODELS))
def test_rendered_files_match_the_golden_files(name: str) -> None:
    golden = {
        str(path.relative_to(GOLDEN / name)): path.read_text(encoding="utf-8")
        for path in sorted((GOLDEN / name).rglob("*"))
        if path.is_file()
    }

    rendered = dict(ComposeTarget().render(MODELS[name]))

    assert rendered == golden, "run `python scripts/render_golden.py` and review the diff"


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_service_publishes_on_loopback_only(name: str) -> None:
    services = services_of(MODELS[name]).values()
    ports = [port for service in services for port in service.get("ports", [])]

    assert ports
    assert all(port.startswith("127.0.0.1:") for port in ports)
    assert all("network_mode" not in service for service in services)


@pytest.mark.parametrize("name", KEYED)
def test_a_keyed_engine_starts_with_its_key_read_from_the_environment(name: str) -> None:
    model = MODELS[name]
    command = services_of(model)[model.engine]["command"]

    reference = command[command.index("--api-key") + 1]

    assert reference == f"${{{ENGINES[model.engine].api_key_env}:?set in .env}}"


def test_the_port_option_moves_only_the_host_side() -> None:
    services = services_of(MODELS["qwen-05b"], ComposeTarget(port=11500))

    assert services["ollama"]["ports"] == ["127.0.0.1:11500:11434"]


def test_every_engine_has_a_compose_service() -> None:
    assert set(ENGINES) == set(get_args(Engine))


def test_env_example_names_every_engine_key_and_holds_no_value() -> None:
    text = (INFRA / ".env.example").read_text(encoding="utf-8")
    entries = [line for line in text.splitlines() if line and not line.startswith("#")]

    keys = {engine.api_key_env for engine in ENGINES.values() if engine.api_key_env}
    assert entries == sorted(f"{key}=" for key in keys)


def test_spec_rebuilds_the_target() -> None:
    target = ComposeTarget(port=9000, ready_timeout=60)

    assert build(target.spec()).spec() == target.spec()


@pytest.fixture
def docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DockerCalls:
    """A fake `docker` on PATH that records each call and prints a loopback port for `port`."""
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    script = bin_directory / "docker"
    script.write_text(FAKE_DOCKER.format(python=sys.executable))
    script.chmod(0o755)
    log = tmp_path / "docker.jsonl"
    monkeypatch.setenv("PATH", f"{bin_directory}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))

    def calls() -> list[dict[str, Any]]:
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    return calls


def serving(model: ModelEntry, engine: ScriptedEngine) -> ComposeTarget:
    """A target whose endpoint answers from `engine` as if compose had started it."""
    engine.served.add(model.model)
    return ComposeTarget(
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(engine.answer)),
        bench=ScriptedBench(),
    )


def project_arguments(name: str) -> list[str]:
    return ["compose", "--project-name", f"swiftannotate-{name}", "--file", "-"]


async def test_a_deploy_drives_compose_on_the_entry_project_and_returns_its_port(
    docker: DockerCalls,
) -> None:
    model = MODELS["qwen-05b"]
    target = serving(model, ScriptedEngine(api_key_env=None))

    provider = await target.deploy(model)

    calls = docker()
    assert provider == Provider("ollama", "http://127.0.0.1:11434/v1", None, "json_schema")
    assert all(call["arguments"][:5] == project_arguments("qwen-05b") for call in calls)
    assert all(call["stdin"] == target.render(model)["compose.yaml"] for call in calls)
    assert ["ollama", "pull", "qwen2.5:0.5b"] in [call["arguments"][-3:] for call in calls]


async def test_a_failed_gate_brings_down_only_the_entry_project_and_its_volumes(
    docker: DockerCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VLLM_API_KEY", "vllm-secret")
    model = MODELS["qwen-7b"]
    target = serving(model, ScriptedEngine(api_key_env="VLLM_API_KEY", checks_key=False))

    with pytest.raises(GateError):
        await target.deploy(model)

    assert docker()[-1]["arguments"] == [
        *project_arguments("qwen-7b"),
        "down",
        "--volumes",
        "--remove-orphans",
    ]


async def test_a_failed_compose_command_raises_and_still_brings_the_project_down(
    docker: DockerCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DOCKER_FAILS", "up")

    with pytest.raises(DeployError, match="on purpose"):
        await ComposeTarget().deploy(MODELS["qwen-05b"])

    assert docker()[-1]["arguments"][5] == "down"


async def test_teardown_can_read_the_file_without_the_engine_key(
    docker: DockerCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VLLM_API_KEY", raising=False)

    await ComposeTarget().teardown(MODELS["qwen-7b"])

    assert docker()[-1]["key"]
    assert "VLLM_API_KEY" not in os.environ


async def test_a_machine_without_docker_gets_a_deploy_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(DeployError):
        await ComposeTarget().teardown(MODELS["qwen-05b"])


@pytest.mark.live
class TestComposeTargetLive(DeployTargetContract):
    @pytest.fixture
    def connector(self) -> MakeTarget:
        return ComposeTarget

    @pytest.fixture
    def model(self) -> ModelEntry:
        return MODELS["qwen-05b"]


def listening_addresses(port: int) -> list[str]:
    """Local addresses of the TCP sockets listening on `port`, from ss or, without it, lsof."""
    if shutil.which("ss"):
        out = subprocess.run(
            ["ss", "-Htln", "sport", "=", f":{port}"], capture_output=True, text=True, check=True
        ).stdout
        return [line.split()[3] for line in out.splitlines() if line.strip()]
    out = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fn"], capture_output=True, text=True
    ).stdout
    return [line[1:] for line in out.splitlines() if line.startswith("n")]


@pytest.mark.live
async def test_a_live_deploy_listens_on_loopback_only() -> None:
    model = MODELS["qwen-05b"]
    target = ComposeTarget()
    provider = await target.deploy(model)
    try:
        port = urlsplit(provider.base_url).port
        assert port is not None
        addresses = listening_addresses(port)
    finally:
        await target.teardown(model)

    assert addresses
    assert all(address.startswith("127.0.0.1:") for address in addresses), addresses
