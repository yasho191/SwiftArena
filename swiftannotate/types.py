"""Data types shared by every component."""

from dataclasses import dataclass, field
from typing import Generic, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from pydantic.json_schema import SkipJsonSchema

T = TypeVar("T")

JsonDict = dict[str, JsonValue]


class Usage(BaseModel):
    """Tokens spent by model calls."""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


class Item(BaseModel):
    """A unit of data to label; `id` is unique and stable across runs."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)


class TextPart(BaseModel):
    """Text content of a message."""

    model_config = ConfigDict(frozen=True)

    type: Literal["text"] = "text"
    text: str


class Message(BaseModel):
    """One conversation turn."""

    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str | list[TextPart]

    @classmethod
    def system(cls, text: str) -> Self:
        """A system turn."""
        return cls(role="system", content=text)

    @classmethod
    def user(cls, *parts: str | TextPart) -> Self:
        """A user turn; one string stays plain text, anything else becomes a list of parts."""
        if len(parts) == 1 and isinstance(parts[0], str):
            return cls(role="user", content=parts[0])
        return cls(
            role="user",
            content=[TextPart(text=part) if isinstance(part, str) else part for part in parts],
        )

    @classmethod
    def assistant(cls, text: str) -> Self:
        """An assistant turn."""
        return cls(role="assistant", content=text)


class PromptResponse(Item):
    """One prompt, one response, and an optional gold reference."""

    prompt: list[Message]
    response: str
    reference: str | None = None


@dataclass(frozen=True)
class Output(Generic[T]):
    """A component's result and the tokens spent producing it."""

    value: T
    usage: Usage = field(default_factory=Usage)


class Score(BaseModel):
    """A value in [0, 1] with a reason: both a judge's reward and a validator's verdict."""

    model_config = ConfigDict(frozen=True)

    value: float = Field(ge=0.0, le=1.0)
    reason: str
    # A breakdown by sub-judge or criterion, filled by code and never asked of a model.
    breakdown: SkipJsonSchema[dict[str, float]] = {}
