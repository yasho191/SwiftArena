from collections.abc import Sequence

import pytest
from pydantic import BaseModel, JsonValue

from swiftannotate.backends import Backend, RetryPolicy
from swiftannotate.components import ComponentSpec
from swiftannotate.errors import BackendError, OutputParseError, TransientBackendError
from swiftannotate.testing import ScriptedBackend
from swiftannotate.types import Message, Output, Usage

PROMPT = [Message.user("What is 2 + 2?")]


class Answer(BaseModel):
    answer: int


class FailingBackend(Backend):
    """Raises `error` for the first `failures` calls, then answers 4."""

    def __init__(self, error: Exception, failures: int) -> None:
        super().__init__(retry=RetryPolicy(max_attempts=4, base_delay=0.0))
        self.error = error
        self.failures = failures
        self.calls = 0

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return Output('{"answer": 4}')

    def spec(self) -> ComponentSpec:
        return ComponentSpec(type="failing", params={})


async def test_scripted_backend_returns_validated_output() -> None:
    backend = ScriptedBackend([{"answer": 4}], input_tokens=7, output_tokens=2)

    output = await backend.complete(PROMPT, Answer)

    assert output == Output(Answer(answer=4), Usage(input_tokens=7, output_tokens=2))
    assert backend.calls == [PROMPT]


async def test_transient_errors_are_retried_until_success() -> None:
    backend = FailingBackend(TransientBackendError("429"), failures=3)

    output = await backend.complete(PROMPT, Answer)

    assert output.value == Answer(answer=4)
    assert backend.calls == 4


async def test_transient_errors_stop_after_max_attempts() -> None:
    backend = FailingBackend(TransientBackendError("503"), failures=10)

    with pytest.raises(TransientBackendError):
        await backend.complete(PROMPT, Answer)
    assert backend.calls == 4


@pytest.mark.parametrize("error", [BackendError("401"), RuntimeError("bug")])
async def test_non_retryable_errors_are_raised_on_first_attempt(error: Exception) -> None:
    backend = FailingBackend(error, failures=10)

    with pytest.raises(type(error)):
        await backend.complete(PROMPT, Answer)
    assert backend.calls == 1


@pytest.mark.parametrize("reply", [{"answer": "four"}, {"wrong": 4}, "not json"])
async def test_output_that_fails_the_schema_raises_output_parse_error(reply: JsonValue) -> None:
    backend = ScriptedBackend([reply])

    with pytest.raises(OutputParseError):
        await backend.complete(PROMPT, Answer)
    assert len(backend.calls) == backend.retry.max_attempts


async def test_parse_failure_is_retried_and_its_tokens_are_counted() -> None:
    backend = ScriptedBackend(["{truncated", {"answer": 4}], input_tokens=10, output_tokens=3)

    output = await backend.complete(PROMPT, Answer)

    assert output == Output(Answer(answer=4), Usage(input_tokens=20, output_tokens=6))


def test_retry_delay_is_capped_by_max_delay() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=5.0)

    delays = [policy.delay(attempt) for attempt in range(1, 10) for _ in range(50)]

    assert all(0.0 <= delay <= 5.0 for delay in delays)
    assert max(policy.delay(1) for _ in range(200)) <= 1.0


def test_retry_policy_needs_one_attempt() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=0)
