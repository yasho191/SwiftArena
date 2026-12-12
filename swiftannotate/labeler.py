"""The Labeler: per-item policy that annotates, validates, and retries with the critique."""

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from swiftannotate.annotators import Annotator, Feedback, Validator
from swiftannotate.components import ComponentSpec, Journal, RunContext, spec_of
from swiftannotate.errors import ItemError
from swiftannotate.types import Item, JsonDict, Score, Usage

ItemT = TypeVar("ItemT", bound=Item)
LabelT = TypeVar("LabelT", bound=BaseModel)

_FROZEN = ConfigDict(frozen=True)


class Attempt(BaseModel):
    """A rejected label and the validation that rejected it."""

    model_config = _FROZEN

    label: JsonDict
    validation: Score


class Accepted(BaseModel):
    """The validator scored the label at or above the threshold."""

    model_config = _FROZEN

    status: Literal["accepted"] = "accepted"
    item_id: str
    label: JsonDict
    validation: Score
    previous_attempts: list[Attempt] = []
    usage: Usage = Usage()


class Rejected(BaseModel):
    """Every attempt scored below the threshold; this is the last one."""

    model_config = _FROZEN

    status: Literal["rejected"] = "rejected"
    item_id: str
    label: JsonDict
    validation: Score
    previous_attempts: list[Attempt] = []
    usage: Usage = Usage()


class Unvalidated(BaseModel):
    """No validator ran, the normal case for a judge producing rewards."""

    model_config = _FROZEN

    status: Literal["unvalidated"] = "unvalidated"
    item_id: str
    label: JsonDict
    usage: Usage = Usage()


class Failed(BaseModel):
    """The item raised an `ItemError`."""

    model_config = _FROZEN

    status: Literal["failed"] = "failed"
    item_id: str
    error: str
    previous_attempts: list[Attempt] = []
    usage: Usage = Usage()


LabelRecord = Annotated[Accepted | Rejected | Unvalidated | Failed, Field(discriminator="status")]
LABEL_RECORD: TypeAdapter[LabelRecord] = TypeAdapter(LabelRecord)


class Labeler(Generic[ItemT, LabelT]):
    """Annotates one item, validates the label, and retries with the critique as feedback."""

    def __init__(
        self,
        annotator: Annotator[ItemT, LabelT],
        validator: Validator[ItemT, LabelT] | None = None,
        *,
        threshold: float = 0.5,
        max_attempts: int = 3,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if validator is not None and annotator.deterministic and max_attempts > 1:
            raise ValueError(
                "a deterministic annotator returns the same label on every attempt; "
                "use max_attempts=1"
            )
        self.annotator = annotator
        self.validator = validator
        self.threshold = float(threshold)
        self.max_attempts = max_attempts

    async def label(self, item: ItemT, journal: Journal | None = None) -> LabelRecord:
        """Label one item; with a journal, results already recorded are replayed, not recomputed."""
        ctx = RunContext(item.id, journal)
        usage = Usage()
        attempts: list[Attempt] = []
        feedback: Feedback[LabelT] | None = None
        try:
            for number in range(1, self.max_attempts + 1):
                key = f"attempt-{number}"
                output = await ctx.annotate(f"{key}/annotate", self.annotator, item, feedback)
                usage += output.usage
                label = output.value.model_dump(mode="json")
                if self.validator is None:
                    return Unvalidated(item_id=item.id, label=label, usage=usage)
                verdict = await ctx.validate(f"{key}/validate", self.validator, item, output.value)
                usage += verdict.usage
                if verdict.value.value >= self.threshold:
                    return Accepted(
                        item_id=item.id,
                        label=label,
                        validation=verdict.value,
                        previous_attempts=attempts,
                        usage=usage,
                    )
                attempts.append(Attempt(label=label, validation=verdict.value))
                feedback = Feedback(output.value, verdict.value.reason)
        except ItemError as error:
            return Failed(
                item_id=item.id,
                error=f"{type(error).__name__}: {error}",
                previous_attempts=attempts,
                usage=usage,
            )
        last = attempts.pop()
        return Rejected(
            item_id=item.id,
            label=last.label,
            validation=last.validation,
            previous_attempts=attempts,
            usage=usage,
        )

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            annotator=self.annotator,
            validator=self.validator,
            threshold=self.threshold,
            max_attempts=self.max_attempts,
        )

    @property
    def fingerprint(self) -> str:
        """Stable hash of the spec; a run directory belongs to exactly one fingerprint."""
        return self.spec().fingerprint()
