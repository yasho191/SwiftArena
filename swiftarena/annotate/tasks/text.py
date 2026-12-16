import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model

from swiftarena.annotate.annotators import Feedback, LLMAnnotator, LLMValidator, RunContext, Score
from swiftarena.annotate.errors import Undecidable
from swiftarena.annotate.judges import code_judge
from swiftarena.backends.base import Backend
from swiftarena.components import ComponentSpec, spec_of
from swiftarena.sources.jsonl import JsonlSource
from swiftarena.types import Message, Output, PromptResponse


def prompt_responses(path: str | Path) -> JsonlSource[PromptResponse]:
    return JsonlSource(path, PromptResponse)


class Classification(BaseModel):
    label: str


class TextClassifier(LLMAnnotator[PromptResponse, Classification]):
    """Labels a response with one of `labels`; the output schema allows no other value."""

    default_instructions = (
        "You classify an assistant's response. Reply with exactly one of the allowed labels."
    )

    def __init__(
        self, backend: Backend, labels: Sequence[str], *, instructions: str | None = None
    ) -> None:
        if not labels or len(set(labels)) != len(labels):
            raise ValueError("labels must be non-empty and distinct")
        super().__init__(backend, instructions=instructions)
        self.labels = list(labels)
        allowed: Any = Literal.__getitem__(tuple(self.labels))
        self.label_type = create_model("Classification", __base__=Classification, label=allowed)

    def build_prompt(self, item: PromptResponse) -> list[Message]:
        return [Message.user(f"{_render(item)}\n\nAllowed labels: {', '.join(self.labels)}")]

    def spec(self) -> ComponentSpec:
        return spec_of(
            self, backend=self.backend, labels=self.labels, instructions=self.instructions
        )


class ClassificationValidator(LLMValidator[PromptResponse, Classification]):
    """Asks a model whether a label fits the response; the critique names the right label."""

    default_instructions = (
        "You review a label given to an assistant's response. Give a value of 1 if the label "
        "is correct and 0 if it is wrong. In the reason, explain why in one or two sentences, "
        "and name the correct label when this one is wrong."
    )

    def build_prompt(self, item: PromptResponse, label: Classification) -> list[Message]:
        return [Message.user(f"{_render(item)}\n\nProposed label: {label.label}")]


class CriterionScore(BaseModel):
    reason: str
    score: float = Field(ge=0.0, le=1.0)


class RubricJudge(LLMAnnotator[PromptResponse, Score]):
    """Scores a response per criterion; the overall value is their weighted mean, in code."""

    label_type = Score
    default_instructions = (
        "You grade an assistant's response against a rubric. For each criterion, give a short "
        "reason, then a score from 0 (does not meet it) to 1 (fully meets it)."
    )

    def __init__(
        self,
        backend: Backend,
        criteria: Mapping[str, str],
        *,
        weights: Mapping[str, float] | None = None,
        instructions: str | None = None,
    ) -> None:
        weights = weights or {}
        if not criteria:
            raise ValueError("a rubric needs at least one criterion")
        if unknown := set(weights) - set(criteria):
            raise ValueError(f"weights for unknown criteria: {sorted(unknown)}")
        super().__init__(backend, instructions=instructions)
        self.criteria = dict(criteria)
        self.weights = {name: float(weights.get(name, 1.0)) for name in self.criteria}
        if min(self.weights.values()) < 0 or sum(self.weights.values()) <= 0:
            raise ValueError("weights must be non-negative with a positive sum")
        fields: dict[str, Any] = {
            f"criterion_{n}": (CriterionScore, Field(alias=name))
            for n, name in enumerate(self.criteria)
        }
        self._scores_type = create_model("RubricScores", **fields)

    def build_prompt(self, item: PromptResponse) -> list[Message]:
        rubric = "\n".join(f"- {name}: {text}" for name, text in self.criteria.items())
        return [Message.user(f"Rubric:\n{rubric}\n\n{_render(item)}")]

    async def annotate(
        self, item: PromptResponse, ctx: RunContext, feedback: Feedback[Score] | None = None
    ) -> Output[Score]:
        output = await self.backend.complete(self.messages(item, feedback), self._scores_type)
        scores = {
            name: CriterionScore.model_validate(verdict)
            for name, verdict in output.value.model_dump(by_alias=True).items()
        }
        total = sum(self.weights.values())
        return Output(
            Score(
                value=sum(self.weights[name] * s.score for name, s in scores.items()) / total,
                reason="\n".join(f"{name}: {s.reason}" for name, s in scores.items()),
                breakdown={name: s.score for name, s in scores.items()},
            ),
            output.usage,
        )

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            backend=self.backend,
            criteria=self.criteria,
            weights=self.weights,
            instructions=self.instructions,
        )


@code_judge(version="1")
def exact_match(item: PromptResponse) -> Score:
    """1 when the response equals the reference, ignoring case, whitespace, and a final period."""
    hit = _normalize(item.response) == _normalize(_reference(item))
    return Score(value=float(hit), reason="matches the reference" if hit else "differs")


def _compiles(*, pattern: str) -> None:
    try:
        re.compile(pattern)
    except re.error as error:
        raise ValueError(f"pattern {pattern!r} is not a regular expression: {error}") from error


@code_judge(version="1", check_options=_compiles)
def regex_answer(item: PromptResponse, *, pattern: str = r"(?i)\banswer\s*[:=]\s*(.+)") -> Score:
    """1 when the last `pattern` match (its first group, if any) equals the reference."""
    matches = list(re.finditer(pattern, item.response))
    if not matches:
        raise Undecidable(f"no answer matches {pattern!r}")
    last = matches[-1]
    answer = last.group(1) if last.re.groups else last.group(0)
    hit = _normalize(answer) == _normalize(_reference(item))
    return Score(value=float(hit), reason=f"extracted {answer.strip()!r}")


@code_judge(version="1")
def json_valid(item: PromptResponse) -> Score:
    try:
        json.loads(item.response)
    except json.JSONDecodeError as error:
        return Score(value=0.0, reason=f"invalid JSON: {error}")
    return Score(value=1.0, reason="valid JSON")


def _has_a_constraint(
    *,
    min_words: int | None,
    max_words: int | None,
    include: Sequence[str],
    exclude: Sequence[str],
) -> None:
    if min_words is None and max_words is None and not include and not exclude:
        raise ValueError(
            "follows_constraints needs a constraint: set min_words, max_words, include, "
            "or exclude with with_options(...)"
        )


@code_judge(version="1", check_options=_has_a_constraint)
def follows_constraints(
    item: PromptResponse,
    *,
    min_words: int | None = None,
    max_words: int | None = None,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
) -> Score:
    """The fraction of configured constraints the response meets, broken down per constraint."""
    words = len(item.response.split())
    text = item.response.casefold()
    checks = {
        **({} if min_words is None else {"min_words": words >= min_words}),
        **({} if max_words is None else {"max_words": words <= max_words}),
        **{f"include:{word}": word.casefold() in text for word in include},
        **{f"exclude:{word}": word.casefold() not in text for word in exclude},
    }
    failed = [name for name, passed in checks.items() if not passed]
    return Score(
        value=sum(checks.values()) / len(checks),
        reason=f"failed {', '.join(failed)}" if failed else "meets every constraint",
        breakdown={name: float(passed) for name, passed in checks.items()},
    )


def _render(item: PromptResponse) -> str:
    turns = "\n".join(f"[{message.role}] {_text(message)}" for message in item.prompt)
    text = f"Conversation:\n{turns}\n\nResponse to judge:\n{item.response}"
    if item.reference is not None:
        text += f"\n\nReference answer:\n{item.reference}"
    return text


def _text(message: Message) -> str:
    if isinstance(message.content, str):
        return message.content
    return "".join(part.text for part in message.content)


def _reference(item: PromptResponse) -> str:
    if item.reference is None:
        raise Undecidable("item has no reference")
    return item.reference


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold().removesuffix(".")
