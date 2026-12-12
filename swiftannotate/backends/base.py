"""The backend contract: one model call that returns validated structured output."""

import asyncio
import random
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

from swiftannotate.components import ComponentSpec, spec_of
from swiftannotate.errors import BackendError, OutputParseError
from swiftannotate.types import JsonDict, Message, Output, Usage

ModelT = TypeVar("ModelT", bound=BaseModel)

_CONSTRAINT_KEYWORDS = frozenset(
    {
        "exclusiveMaximum",
        "exclusiveMinimum",
        "format",
        "maxItems",
        "maxLength",
        "maxProperties",
        "maximum",
        "minItems",
        "minLength",
        "minProperties",
        "minimum",
        "multipleOf",
        "pattern",
        "uniqueItems",
    }
)
_NAME_MAPS = frozenset({"$defs", "definitions", "properties"})


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with full jitter for retryable backend errors."""

    max_attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

    def delay(self, attempt: int) -> float:
        """Seconds to wait after failed attempt number `attempt`, counting from 1."""
        return random.uniform(0.0, min(self.max_delay, self.base_delay * 2 ** (attempt - 1)))

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            max_attempts=self.max_attempts,
            base_delay=float(self.base_delay),
            max_delay=float(self.max_delay),
        )


DEFAULT_RETRY = RetryPolicy()


class Backend(ABC):
    """One model call that returns validated structured output; subclasses write `_complete`."""

    def __init__(self, *, retry: RetryPolicy = DEFAULT_RETRY) -> None:
        self.retry = retry

    async def complete(
        self, messages: Sequence[Message], output_type: type[ModelT]
    ) -> Output[ModelT]:
        """Call the model and parse its reply as `output_type`, retrying retryable errors."""
        usage = Usage()
        attempt = 1
        while True:
            try:
                reply = await self._complete(messages, output_type)
                usage += reply.usage
                return Output(_parse(reply.value, output_type), usage)
            except BackendError as error:
                if not error.retryable or attempt == self.retry.max_attempts:
                    raise
            await asyncio.sleep(self.retry.delay(attempt))
            attempt += 1

    @abstractmethod
    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        """Make one provider call and return the reply text that should parse as `output_type`."""

    @abstractmethod
    def spec(self) -> ComponentSpec: ...


def strip_constraints(schema: JsonDict) -> JsonDict:
    """Drop constraint keywords, which providers support unevenly; pydantic still enforces them."""
    return {
        key: _strip_names(value) if key in _NAME_MAPS else _strip(value)
        for key, value in schema.items()
        if key not in _CONSTRAINT_KEYWORDS
    }


def _strip(node: JsonValue) -> JsonValue:
    if isinstance(node, dict):
        return strip_constraints(node)
    if isinstance(node, list):
        return [_strip(item) for item in node]
    return node


def _strip_names(node: JsonValue) -> JsonValue:
    if isinstance(node, dict):
        return {name: _strip(schema) for name, schema in node.items()}
    return node


def _parse(text: str, output_type: type[ModelT]) -> ModelT:
    try:
        return output_type.model_validate_json(text)
    except ValidationError as error:
        raise OutputParseError(str(error)) from error
