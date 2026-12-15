from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import ClassVar, Generic, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from swiftarena.backends.base import Backend
from swiftarena.components import ComponentSpec, spec_of
from swiftarena.types import Item, JsonDict, Message, Output, Usage

ItemT = TypeVar("ItemT", bound=Item)
ItemT_contra = TypeVar("ItemT_contra", bound=Item, contravariant=True)
LabelT = TypeVar("LabelT", bound=BaseModel)
LabelT_contra = TypeVar("LabelT_contra", bound=BaseModel, contravariant=True)
ModelT = TypeVar("ModelT", bound=BaseModel)


class Score(BaseModel):
    """A value in [0, 1] with a reason: both a judge's reward and a validator's verdict."""

    model_config = ConfigDict(frozen=True)

    value: float = Field(ge=0.0, le=1.0)
    reason: str
    breakdown: SkipJsonSchema[dict[str, float]] = {}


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
        self, item: ItemT_contra, ctx: "RunContext", feedback: Feedback[LabelT] | None = None
    ) -> Output[LabelT]: ...

    def spec(self) -> ComponentSpec: ...


class Validator(Protocol[ItemT_contra, LabelT_contra]):
    """Scores a label in [0, 1] with a reason."""

    deterministic: bool

    async def validate(
        self, item: ItemT_contra, label: LabelT_contra, ctx: "RunContext"
    ) -> Output[Score]: ...

    def spec(self) -> ComponentSpec: ...


class Journal(Protocol):
    """Where a run context records each child result, keyed by item id and key path."""

    def get(self, item_id: str, path: str) -> JsonDict | None: ...
    def put(self, item_id: str, path: str, output: JsonDict) -> None: ...


class InMemoryJournal:
    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], JsonDict] = {}

    def get(self, item_id: str, path: str) -> JsonDict | None:
        return self._entries.get((item_id, path))

    def put(self, item_id: str, path: str, output: JsonDict) -> None:
        self._entries[(item_id, path)] = output


class RunContext:
    """Runs child components for one item and replays results already in the journal."""

    def __init__(self, item_id: str, journal: Journal | None = None, *, path: str = "") -> None:
        self.item_id = item_id
        self.journal: Journal = InMemoryJournal() if journal is None else journal
        self.path = path

    async def annotate(
        self,
        key: str,
        annotator: Annotator[ItemT, LabelT],
        item: ItemT,
        feedback: Feedback[LabelT] | None = None,
    ) -> Output[LabelT]:
        """Label `item` with `annotator` under `key`, or replay the recorded label."""
        return await self._recorded(
            key, annotator.label_type, lambda ctx: annotator.annotate(item, ctx, feedback)
        )

    async def validate(
        self, key: str, validator: Validator[ItemT, LabelT], item: ItemT, label: LabelT
    ) -> Output[Score]:
        """Score `label` with `validator` under `key`, or replay the recorded score."""
        return await self._recorded(key, Score, lambda ctx: validator.validate(item, label, ctx))

    async def _recorded(
        self,
        key: str,
        value_type: type[ModelT],
        run: "Callable[[RunContext], Awaitable[Output[ModelT]]]",
    ) -> Output[ModelT]:
        path = f"{self.path}/{key}" if self.path else key
        entry = self.journal.get(self.item_id, path)
        if entry is not None:
            return Output(
                value_type.model_validate(entry["value"]), Usage.model_validate(entry["usage"])
            )
        output = await run(RunContext(self.item_id, self.journal, path=path))
        self.journal.put(
            self.item_id,
            path,
            {"value": output.value.model_dump(mode="json"), "usage": output.usage.model_dump()},
        )
        return output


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
