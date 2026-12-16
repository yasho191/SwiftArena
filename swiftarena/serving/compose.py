import asyncio
import contextlib
import os
from asyncio.subprocess import PIPE
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

import httpx2

from swiftarena.backends.litellm import CompletionFn
from swiftarena.components import ComponentSpec, spec_of
from swiftarena.serving.base import Bench, DeployError, DeployTarget, Endpoint, Engine, ModelEntry
from swiftarena.serving.bench import bench

VLLM_IMAGE = (
    "vllm/vllm-openai:v0.35.0"
    "@sha256:626d4b152473e627bf5e90e91e4e37a654e9e3701c27926e89acec55a6cc3c56"
)
OLLAMA_IMAGE = (
    "ollama/ollama:0.40.22@sha256:d7edb5650ebf7affccf385e66c64dd65c73bb4d49b8d56f9d1250f5873ffcc06"
)

Service = dict[str, object]


@dataclass(frozen=True)
class ComposeEngine:
    """How compose runs an engine: image, container port, key variable, service, setup command."""

    image: str
    port: int
    api_key_env: str | None
    service: Callable[[ModelEntry], Service]
    setup: Callable[[ModelEntry], Sequence[str]] | None = None


def _vllm(model: ModelEntry) -> Service:
    flags = ["--tensor-parallel-size", str(model.tensor_parallel)]
    flags += ["--max-model-len", str(model.context)]
    if model.quantization is not None:
        flags += ["--quantization", model.quantization]
    probe = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
    return {
        "entrypoint": ["vllm", "serve"],
        "command": [model.model, *flags, "--api-key", "${VLLM_API_KEY:?set in .env}"],
        "volumes": ["models:/root/.cache/huggingface"],
        "shm_size": "8gb",
        "healthcheck": {
            "test": ["CMD", "python3", "-c", probe],
            "interval": "10s",
            "timeout": "5s",
            "retries": 3,
            "start_period": "30m",
        },
    }


def _ollama(model: ModelEntry) -> Service:
    return {
        "environment": {"OLLAMA_CONTEXT_LENGTH": str(model.context)},
        "volumes": ["models:/root/.ollama"],
        "healthcheck": {
            "test": ["CMD", "ollama", "list"],
            "interval": "2s",
            "timeout": "5s",
            "retries": 30,
        },
    }


ENGINES: Mapping[Engine, ComposeEngine] = MappingProxyType(
    {
        "vllm": ComposeEngine(VLLM_IMAGE, 8000, "VLLM_API_KEY", _vllm),
        "ollama": ComposeEngine(
            OLLAMA_IMAGE, 11434, None, _ollama, setup=lambda model: ["ollama", "pull", model.model]
        ),
    }
)


class ComposeTarget(DeployTarget):
    """Serves a model with Docker Compose on this machine, published on 127.0.0.1 only."""

    def __init__(
        self,
        *,
        port: int | None = None,
        ready_timeout: float = 1800.0,
        http_client: httpx2.AsyncClient | None = None,
        acompletion: CompletionFn | None = None,
        bench: Bench = bench,
    ) -> None:
        super().__init__(
            ready_timeout=ready_timeout,
            http_client=http_client,
            acompletion=acompletion,
            bench=bench,
        )
        self.port = port

    def spec(self) -> ComponentSpec:
        return spec_of(self, port=self.port, runtime={"ready_timeout": self.ready_timeout})

    def _render(self, model: ModelEntry) -> Mapping[str, str]:
        import yaml

        engine = ENGINES[model.engine]
        service: Service = {
            "image": engine.image,
            **engine.service(model),
            "ports": [f"127.0.0.1:{self.port or engine.port}:{engine.port}"],
        }
        if model.gpu is not None:
            gpus = {"driver": "nvidia", "count": model.tensor_parallel, "capabilities": ["gpu"]}
            service["deploy"] = {"resources": {"reservations": {"devices": [gpus]}}}
        document = {
            "name": _project(model),
            "services": {model.engine: service},
            "volumes": {"models": {}},
        }
        header = (
            f"# Rendered by ComposeTarget from the {model.name} entry of infra/models.yaml.\n"
            "# Ports publish on 127.0.0.1 only. From another machine, use an SSH local forward.\n"
        )
        return {"compose.yaml": header + yaml.safe_dump(document, sort_keys=False, width=1000)}

    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        compose_file = files["compose.yaml"]
        await _compose(model, compose_file, "up", "--detach", "--wait")
        setup = ENGINES[model.engine].setup
        if setup is not None:
            await _compose(model, compose_file, "exec", "-T", model.engine, *setup(model))

    async def _endpoint(self, model: ModelEntry) -> Endpoint:
        engine = ENGINES[model.engine]
        published = await _compose(
            model, self.render(model)["compose.yaml"], "port", model.engine, str(engine.port)
        )
        addresses = published.split()
        if not addresses:
            raise DeployError(f"{_project(model)} publishes no port for {model.engine}")
        return Endpoint(f"openai/{model.model}", f"http://{addresses[0]}/v1", engine.api_key_env)

    async def _destroy(self, model: ModelEntry) -> None:
        key_env = ENGINES[model.engine].api_key_env
        environment = None
        if key_env is not None and not os.environ.get(key_env):
            # `down` starts nothing, but compose interpolates the whole file before it runs.
            environment = {**os.environ, key_env: "unused-by-down"}
        await _compose(
            model,
            self.render(model)["compose.yaml"],
            "down",
            "--volumes",
            "--remove-orphans",
            environment=environment,
        )


def _project(model: ModelEntry) -> str:
    return f"swiftarena-{model.name}"


async def _compose(
    model: ModelEntry,
    compose_file: str,
    *arguments: str,
    environment: Mapping[str, str] | None = None,
) -> str:
    command = ["docker", "compose", "--project-name", _project(model), "--file", "-", *arguments]
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=PIPE, stdout=PIPE, stderr=PIPE, env=environment
        )
    except FileNotFoundError as error:
        raise DeployError("docker is not on PATH; install Docker with Compose v2") from error
    try:
        stdout, stderr = await process.communicate(compose_file.encode())
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        await process.wait()
        raise
    if process.returncode != 0:
        raise DeployError(
            f"docker compose {' '.join(arguments)} exited {process.returncode}: "
            f"{stderr.decode(errors='replace').strip()}"
        )
    return stdout.decode()
