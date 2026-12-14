import asyncio
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

from swiftannotate.components import ComponentSpec
from swiftannotate.connectors import DEFAULT_RETRY, RetryPolicy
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
