"""The provider contract suite: offline on a scripted engine, live on every provider we reach."""

import asyncio
import os
import shutil
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import get_args

import httpx2
import pytest
from pydantic import JsonValue

from swiftarena.backends import PROVIDERS, OpenAIBackend, Provider, StructuredOutput
from swiftarena.connectors import RetryPolicy
from swiftarena.serving import ComposeTarget, load_models
from swiftarena.testing.contracts import BackendContract
from swiftarena.testing.contracts.backend import REJECTED_KEY, Fault, Grade, MakeBackend, Review
from swiftarena.testing.serving import ScriptedBench, ScriptedEngine

ONE_ATTEMPT = RetryPolicy(max_attempts=1)
UNREACHABLE = "http://127.0.0.1:9/v1"
SCRIPTED_URL = "http://127.0.0.1:8000/v1"
REVIEW = Review(verdict="correct", grade=Grade(score=1.0, reason="2 + 2 is 4"), confident=True)
QWEN_05B = load_models(Path(__file__).parents[2] / "infra" / "models.yaml")["qwen-05b"]


@dataclass(frozen=True)
class Case:
    """A provider the suite runs on, the model it calls there, and request params for that model."""

    provider: Provider
    model: str
    params: Mapping[str, JsonValue] = field(default_factory=dict)


def openai_connector(case: Case, http_client: httpx2.AsyncClient | None = None) -> MakeBackend:
    def make(fault: Fault | None) -> OpenAIBackend:
        if fault == "rejected_key" and case.provider.api_key_env is None:
            pytest.skip(f"{case.provider.name} takes no key")
        return OpenAIBackend(
            case.model,
            provider=case.provider,
            base_url=UNREACHABLE if fault == "unreachable" else None,
            api_key=REJECTED_KEY if fault == "rejected_key" else None,
            params=case.params,
            http_client=http_client,
            retry=ONE_ATTEMPT,
        )

    return make


# Each hosted provider's base URL, key variable, strategy, and model come from its public docs. A
# provider outside PROVIDERS is a candidate: it is registered once its contract run passes.
HOSTED = [
    # developers.openai.com/api/docs/deprecations names gpt-6-luna as the small models' successor.
    Case(PROVIDERS["openai"], "gpt-6-luna"),
    # console.groq.com/docs/structured-outputs lists gpt-oss-20b for strict json_schema.
    Case(
        Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "json_schema"),
        "openai/gpt-oss-20b",
    ),
    # docs.together.ai/docs/json-mode sends json_schema to this model.
    Case(
        Provider("together", "https://api.together.ai/v1", "TOGETHER_API_KEY", "json_schema"),
        "Qwen/Qwen3.5-9B",
    ),
    # openrouter.ai/docs/features/structured-outputs: require_parameters routes only to endpoints
    # that support json_schema.
    Case(
        Provider("openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "json_schema"),
        "openai/gpt-oss-20b",
        {"provider": {"require_parameters": True}},
    ),
    # aistudio.google.com/docs/openai takes response_format schemas on its OpenAI endpoint.
    Case(
        Provider(
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "GEMINI_API_KEY",
            "json_schema",
        ),
        "gemini-3.5-flash-lite",
    ),
]


class TestScriptedProvider(BackendContract):
    """The suite on an in-memory engine that checks the key, once per output strategy."""

    @pytest.fixture(params=get_args(StructuredOutput))
    async def connector(
        self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
    ) -> AsyncIterator[MakeBackend]:
        monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")
        provider = Provider("scripted", SCRIPTED_URL, "SCRIPTED_API_KEY", request.param)
        engine = ScriptedEngine(reply=REVIEW.model_dump_json())
        engine.served.add("scripted-model")

        async def answer(sent: httpx2.Request) -> httpx2.Response:
            if not str(sent.url).startswith(SCRIPTED_URL):
                raise httpx2.ConnectError("connection refused", request=sent)
            return await engine.answer(sent)

        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
            yield openai_connector(Case(provider, "scripted-model"), client)


@pytest.fixture(scope="module")
def ollama() -> Iterator[None]:
    """`qwen-05b` deployed by `ComposeTarget`, which serves it where the `ollama` entry points."""
    if shutil.which("docker") is None:
        if os.environ.get("CI"):
            pytest.fail("the Ollama contract run needs Docker, and CI must provide it")
        pytest.skip("Docker is not installed")
    # Throughput is the serving-compose job's gate. This run proves the registry entry.
    target = ComposeTarget(bench=ScriptedBench())
    served = asyncio.run(target.deploy(QWEN_05B))
    try:
        assert served == PROVIDERS["ollama"]
        yield
    finally:
        asyncio.run(target.teardown(QWEN_05B))


@pytest.mark.live
class TestOllama(BackendContract):
    """The `ollama` entry on a local deploy; CI runs it on every PR and push, and nightly."""

    @pytest.fixture
    def connector(self, ollama: None) -> MakeBackend:
        return openai_connector(Case(PROVIDERS["ollama"], QWEN_05B.model, {"temperature": 0}))


@pytest.mark.live
class TestHosted(BackendContract):
    """Each hosted provider whose key is set; CI runs it nightly with repository secrets."""

    @pytest.fixture(params=HOSTED, ids=lambda case: case.provider.name)
    def connector(self, request: pytest.FixtureRequest) -> MakeBackend:
        case: Case = request.param
        key_env = case.provider.api_key_env or ""
        if not os.environ.get(key_env):
            pytest.skip(f"set {key_env} to run the {case.provider.name} contract")
        return openai_connector(case)
