from collections.abc import Callable
from typing import Literal

import pytest
from pydantic import BaseModel

from swiftarena.backends.base import Backend
from swiftarena.components import build
from swiftarena.errors import BackendError, TransientBackendError
from swiftarena.types import Message

Fault = Literal["rejected_key", "unreachable"]
MakeBackend = Callable[[Fault | None], Backend]

REJECTED_KEY = "swiftarena-contract-rejected-key"
REVIEW_PROMPT = [
    Message.system("You review answers to arithmetic questions."),
    Message.user("Question: what is 2 + 2? Answer: 4. Review the answer."),
]


class Grade(BaseModel):
    score: float
    reason: str


class Review(BaseModel):
    """The suite's output type, whose fields the prompt never names and no constraint narrows."""

    verdict: Literal["correct", "incorrect"]
    grade: Grade
    confident: bool


class BackendContract:
    """Behavior every backend keeps on each provider it reaches; subclass it, override `connector`.

    Against a real provider the tests make model calls, so mark the subclass `live`.
    """

    @pytest.fixture
    def connector(self) -> MakeBackend:
        """A function that returns a backend on the provider under test, with retries off.

        Given `"rejected_key"`, the backend sends `REJECTED_KEY` instead of its key; for a provider
        without key auth, call `pytest.skip`. Given `"unreachable"`, it calls an endpoint that
        refuses connections.
        """
        raise NotImplementedError("override `connector` in the integration's test class")

    async def test_a_reply_follows_the_output_schema(self, connector: MakeBackend) -> None:
        backend = connector(None)
        assert backend.retry.max_attempts == 1, "turn retries off, so one reply that misses fails"

        output = await backend.complete(REVIEW_PROMPT, Review)

        assert type(output.value) is Review

    async def test_a_reply_reports_the_tokens_it_spent(self, connector: MakeBackend) -> None:
        output = await connector(None).complete(REVIEW_PROMPT, Review)

        assert output.usage.input_tokens > 0
        assert output.usage.output_tokens > 0

    async def test_a_rejected_key_raises_an_error_that_is_not_retried(
        self, connector: MakeBackend
    ) -> None:
        backend = connector("rejected_key")

        with pytest.raises(BackendError) as raised:
            await backend.complete(REVIEW_PROMPT, Review)

        assert not raised.value.retryable
        assert REJECTED_KEY not in backend.spec().model_dump_json()

    async def test_an_unreachable_endpoint_raises_an_error_that_is_retried(
        self, connector: MakeBackend
    ) -> None:
        with pytest.raises(TransientBackendError):
            await connector("unreachable").complete(REVIEW_PROMPT, Review)

    def test_spec_rebuilds_the_backend(self, connector: MakeBackend) -> None:
        backend = connector(None)

        rebuilt = build(backend.spec())

        assert type(rebuilt) is type(backend)
        assert rebuilt.spec() == backend.spec()
