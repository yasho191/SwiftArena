"""The provider contract suite: offline on a scripted engine, live on every provider we reach."""

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import get_args

import httpx2
import pytest
from pydantic import JsonValue

from swiftarena.backends import OpenAIBackend, Provider, StructuredOutput
from swiftarena.connectors import RetryPolicy
from swiftarena.testing.contracts import BackendContract
from swiftarena.testing.contracts.backend import REJECTED_KEY, Fault, Grade, MakeBackend, Review
from swiftarena.testing.serving import ScriptedEngine

ONE_ATTEMPT = RetryPolicy(max_attempts=1)
UNREACHABLE = "http://127.0.0.1:9/v1"
SCRIPTED_URL = "http://127.0.0.1:8000/v1"
REVIEW = Review(verdict="correct", grade=Grade(score=1.0, reason="2 + 2 is 4"), confident=True)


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
