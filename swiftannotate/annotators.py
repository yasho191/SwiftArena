"""Annotators turn items into labels; validators score labels. Each comes as code or model."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar, Generic, Protocol, TypeVar

from pydantic import BaseModel

from swiftannotate.backends.base import Backend
from swiftannotate.components import ComponentSpec, RunContext, spec_of
from swiftannotate.types import Item, Message, Output, Score

ItemT = TypeVar("ItemT", bound=Item)
ItemT_contra = TypeVar("ItemT_contra", bound=Item, contravariant=True)
LabelT = TypeVar("LabelT", bound=BaseModel)
LabelT_contra = TypeVar("LabelT_contra", bound=BaseModel, contravariant=True)


@dataclass(frozen=True)
class Feedback(Generic[LabelT]):
    """The rejected label and the validator's critique, passed to the next attempt."""

    previous: LabelT
    critique: str


class Annotator(Protocol[ItemT_contra, LabelT]):
    """Turns an item into a label. A judge is an annotator whose label is a `Score`."""

    label_type: type[LabelT]
    deterministic: bool

    async def annotate(
        self, item: ItemT_contra, ctx: RunContext, feedback: Feedback[LabelT] | None = None
    ) -> Output[LabelT]: ...

    def spec(self) -> ComponentSpec: ...


class Validator(Protocol[ItemT_contra, LabelT_contra]):
    """Scores a label in [0, 1] with a reason."""

    deterministic: bool

    async def validate(
        self, item: ItemT_contra, label: LabelT_contra, ctx: RunContext
    ) -> Output[Score]: ...

    def spec(self) -> ComponentSpec: ...


class _ModelBacked(ABC):
    default_instructions: str
    version: ClassVar[str] = "1"  # Bump when the code that builds the prompt changes.
    deterministic = False

    def __init__(self, backend: Backend, *, instructions: str | None = None) -> None:
        self.backend = backend
        self.instructions = self.default_instructions if instructions is None else instructions

    def spec(self) -> ComponentSpec:
        return spec_of(self, backend=self.backend, instructions=self.instructions)


class LLMAnnotator(_ModelBacked, Generic[ItemT, LabelT]):
    """Model-backed annotator. Set `label_type` and `default_instructions`, then `build_prompt`."""

    label_type: type[LabelT]

    @abstractmethod
    def build_prompt(self, item: ItemT) -> list[Message]:
        """The turns that follow the system instructions."""

    def messages(self, item: ItemT, feedback: Feedback[LabelT] | None = None) -> list[Message]:
        """Instructions and prompt, plus the rejected answer and its critique on a retry."""
        messages = [Message.system(self.instructions), *self.build_prompt(item)]
        if feedback is not None:
            messages += [
                Message.assistant(feedback.previous.model_dump_json()),
                Message.user(
                    f"A reviewer rejected that answer:\n{feedback.critique}\n\n"
                    "Answer again and address the critique."
                ),
            ]
        return messages

    async def annotate(
        self, item: ItemT, ctx: RunContext, feedback: Feedback[LabelT] | None = None
    ) -> Output[LabelT]:
        return await self.backend.complete(self.messages(item, feedback), self.label_type)


class LLMValidator(_ModelBacked, Generic[ItemT, LabelT]):
    """Model-backed validator. Set `default_instructions`, then implement `build_prompt`."""

    @abstractmethod
    def build_prompt(self, item: ItemT, label: LabelT) -> list[Message]:
        """The turns that follow the system instructions."""

    async def validate(self, item: ItemT, label: LabelT, ctx: RunContext) -> Output[Score]:
        messages = [Message.system(self.instructions), *self.build_prompt(item, label)]
        return await self.backend.complete(messages, Score)
