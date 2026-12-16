import asyncio
import ipaddress
import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Self
from urllib.parse import urlsplit

import httpx2
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    ValidationError,
    model_validator,
)

from swiftarena.components import ComponentSpec
from swiftarena.connectors import RetryPolicy
from swiftarena.errors import SwiftArenaError
from swiftarena.serving.bench import BenchError, BenchResult, bench, key_headers
from swiftarena.types import JsonDict

logger = logging.getLogger("swiftarena")

Engine = Literal["vllm", "ollama"]
Gate = Literal["anonymous", "contract", "bench"]

BENCH_FLOOR = 0.8
_POLL_S = 2.0
_CONTRACT_RETRY = RetryPolicy(max_attempts=3, base_delay=0.5)
PROBE = "What is 2 + 2? Reply in JSON with the field `answer`."


class ProbeReply(BaseModel):
    """The probe's output type: any reply that fits it shows structured output works."""

    model_config = ConfigDict(extra="forbid")

    answer: int


class ModelEntry(BaseModel):
    """One model we serve: an entry of `infra/models.yaml`, whose key is `name`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    model: str = Field(min_length=1)
    engine: Engine
    gpu: str | None = None
    tensor_parallel: PositiveInt = 1
    context: PositiveInt
    quantization: str | None = None
    tokenizer: str | None = None
    baseline_tokens_per_s: PositiveFloat | None = None

    @model_validator(mode="after")
    def _fits_its_engine(self) -> Self:
        if self.engine == "vllm" and self.gpu is None:
            raise ValueError("vllm serves on a GPU; set gpu")
        if self.engine == "ollama":
            if ":" not in self.model:
                raise ValueError("name the Ollama tag, such as qwen2.5:0.5b; it is the served id")
            if self.quantization is not None:
                raise ValueError("the Ollama tag picks the quantization; leave quantization unset")
            if self.tensor_parallel > 1:
                raise ValueError("Ollama has no tensor parallelism; leave tensor_parallel at 1")
            if self.tokenizer is None:
                raise ValueError("an Ollama tag is no Hugging Face repo; set tokenizer to one")
        return self


def load_models(path: str | Path) -> Mapping[str, ModelEntry]:
    """The entries of a `models.yaml` file by name; needs the `serving` extra."""
    import yaml

    path = Path(path)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path}: expected a mapping from model names to entries")
    entries = {}
    for name, fields in document.items():
        if not isinstance(fields, dict) or "name" in fields:
            raise ValueError(f"{path}: {name}: expected a mapping of fields; the key is the name")
        try:
            entries[name] = ModelEntry.model_validate({"name": name, **fields})
        except ValidationError as error:
            raise ValueError(f"{path}: {name}: {error}") from error
    return MappingProxyType(entries)


@dataclass(frozen=True)
class Endpoint:
    """A served model: the id its engine lists, its OpenAI-compatible base URL, and key variable."""

    model: str
    api_base: str
    api_key_env: str | None


Bench = Callable[[Endpoint, ModelEntry], Awaitable[BenchResult]]


class DeployError(SwiftArenaError):
    """A deploy or teardown step failed."""


class GateError(DeployError):
    """A deployed endpoint failed the gate that `gate` names; the deploy was torn down."""

    def __init__(self, gate: Gate, message: str) -> None:
        super().__init__(f"{gate} gate: {message}")
        self.gate: Gate = gate


class DeployTarget(ABC):
    """Serves models on infrastructure it creates and names; a subclass writes the hooks."""

    def __init__(
        self,
        *,
        ready_timeout: float = 1800.0,
        http_client: httpx2.AsyncClient | None = None,
        bench: Bench = bench,
    ) -> None:
        self.ready_timeout = float(ready_timeout)
        self.http_client = http_client
        self.bench = bench

    def render(self, model: ModelEntry) -> Mapping[str, str]:
        """The files that serve `model`, by path; they name credentials and never hold one."""
        return MappingProxyType(dict(self._render(model)))

    async def deploy(self, model: ModelEntry) -> Endpoint:
        """Serve `model`, pass the gates, and return its endpoint; any failure tears it down."""
        files = self.render(model)
        try:
            await self._apply(model, files)
            endpoint = await self._endpoint(model)
            if endpoint.api_key_env is not None and not os.environ.get(endpoint.api_key_env):
                raise DeployError(f"set {endpoint.api_key_env} to the key the engine serves with")
            async with AsyncExitStack() as stack:
                http = self.http_client
                if http is None:
                    http = await stack.enter_async_context(httpx2.AsyncClient())
                await _wait_until_listed(http, endpoint, model, self.ready_timeout)
                await _refuses_anonymous(http, endpoint)
                await probe(http, endpoint)
                await _meets_baseline(self.bench, endpoint, model)
        except BaseException:
            await self._destroy(model)
            raise
        return endpoint

    async def teardown(self, model: ModelEntry) -> None:
        """Remove what this target created for `model`; with nothing deployed, do nothing."""
        await self._destroy(model)

    @abstractmethod
    def spec(self) -> ComponentSpec: ...

    @abstractmethod
    def _render(self, model: ModelEntry) -> Mapping[str, str]:
        """The files that serve `model`, from the entry alone, so the output is golden-tested."""

    @abstractmethod
    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        """Create or update what serves `model` from `files`, named so `_destroy` finds it."""

    @abstractmethod
    async def _endpoint(self, model: ModelEntry) -> Endpoint:
        """Where `model` is served and which env var holds its key, read from what is running."""

    @abstractmethod
    async def _destroy(self, model: ModelEntry) -> None:
        """Remove what `_apply` created for `model` and nothing else; absent resources are fine."""


class _Listed(BaseModel):
    id: str


class _Models(BaseModel):
    data: list[_Listed]


async def _wait_until_listed(
    http: httpx2.AsyncClient, endpoint: Endpoint, model: ModelEntry, timeout: float
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not await _lists(http, endpoint, model):
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise DeployError(f"{endpoint.api_base} did not list {model.model} in {timeout:g} s")
        await asyncio.sleep(min(_POLL_S, remaining))


async def _lists(http: httpx2.AsyncClient, endpoint: Endpoint, model: ModelEntry) -> bool:
    try:
        response = await http.get(f"{endpoint.api_base}/models", headers=key_headers(endpoint))
    except httpx2.TransportError:
        return False
    if response.status_code in (401, 403):
        raise DeployError(f"{endpoint.api_base} refused the key in {endpoint.api_key_env}")
    if response.status_code != 200:
        return False
    try:
        listed = _Models.model_validate_json(response.content)
    except ValidationError:
        return False
    return model.model in {entry.id for entry in listed.data}


async def _refuses_anonymous(http: httpx2.AsyncClient, endpoint: Endpoint) -> None:
    if endpoint.api_key_env is None:
        if not _is_loopback(endpoint.api_base):
            raise GateError(
                "anonymous", f"{endpoint.api_base} takes no key, so it must be on loopback"
            )
        return
    unkeyed = [
        http.build_request("GET", f"{endpoint.api_base}/models"),
        http.build_request(
            "POST",
            f"{endpoint.api_base}/chat/completions",
            json={"model": "any", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1},
        ),
    ]
    for request in unkeyed:
        try:
            response = await http.send(request)
        except httpx2.TransportError as error:
            raise GateError("anonymous", f"{request.url} without a key: {error!r}") from error
        if response.status_code not in (401, 403):
            raise GateError(
                "anonymous",
                f"{request.url} answered a request without a key: {response.status_code}",
            )


def _is_loopback(url: str) -> bool:
    try:
        return ipaddress.ip_address(urlsplit(url).hostname or "").is_loopback
    except ValueError:
        return False


async def probe(http: httpx2.AsyncClient, endpoint: Endpoint) -> ProbeReply:
    """Ask `endpoint` for a `ProbeReply` under its JSON schema; anything else fails the contract.

    Network errors, 429s, and 5xx responses are retried, and fail the gate once retries run out.
    """
    url = f"{endpoint.api_base}/chat/completions"
    body: JsonDict = {
        "model": endpoint.model,
        "messages": [{"role": "user", "content": PROBE}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "probe_reply",
                "schema": ProbeReply.model_json_schema(),
                "strict": True,
            },
        },
        "temperature": 0,
        "max_tokens": 64,
    }
    attempt = 1
    while True:
        try:
            response = await http.post(url, headers=key_headers(endpoint), json=body)
        except httpx2.TransportError as error:
            failure = repr(error)
        else:
            if response.status_code != 429 and response.status_code < 500:
                return _read_probe_reply(url, response)
            failure = f"status {response.status_code}"
        if attempt == _CONTRACT_RETRY.max_attempts:
            raise GateError("contract", f"{url} failed {attempt} times, last with {failure}")
        await asyncio.sleep(_CONTRACT_RETRY.delay(attempt))
        attempt += 1


class _Message(BaseModel):
    content: str


class _Choice(BaseModel):
    message: _Message


class _Usage(BaseModel):
    completion_tokens: int


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage


def _read_probe_reply(url: str, response: httpx2.Response) -> ProbeReply:
    if response.status_code != 200:
        raise GateError("contract", f"{url} answered a structured call with {response.status_code}")
    try:
        completion = _Completion.model_validate_json(response.content)
        reply = ProbeReply.model_validate_json(completion.choices[0].message.content)
    except ValidationError as error:
        raise GateError("contract", f"a structured call returned no ProbeReply: {error}") from error
    if completion.usage.completion_tokens == 0:
        raise GateError("contract", "a structured call reported no output tokens")
    return reply


async def _meets_baseline(bench: Bench, endpoint: Endpoint, model: ModelEntry) -> None:
    try:
        result = await bench(endpoint, model)
    except BenchError as error:
        raise GateError("bench", str(error)) from error
    measured = result.output_tokens_per_s
    if model.baseline_tokens_per_s is None:
        logger.warning(
            "%s has no baseline: it served %.1f output tokens/s (TTFT %.0f ms, ITL %.1f ms); "
            "record baseline_tokens_per_s: %.1f in its models.yaml entry",
            model.name,
            measured,
            result.ttft_ms,
            result.itl_ms,
            measured,
        )
        return
    floor = BENCH_FLOOR * model.baseline_tokens_per_s
    if measured < floor:
        raise GateError(
            "bench",
            f"{measured:.1f} output tokens/s is below {floor:.1f}, "
            f"{BENCH_FLOOR:.0%} of the {model.baseline_tokens_per_s:g} baseline",
        )
    logger.info(
        "%s served %.1f output tokens/s against a floor of %.1f (TTFT %.0f ms, ITL %.1f ms)",
        model.name,
        measured,
        floor,
        result.ttft_ms,
        result.itl_ms,
    )
