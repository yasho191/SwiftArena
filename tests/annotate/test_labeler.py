import asyncio
import time

import pytest
from pydantic import BaseModel, JsonValue

from swiftarena.annotate.annotators import InMemoryJournal, LLMAnnotator, LLMValidator, Score
from swiftarena.annotate.errors import Undecidable
from swiftarena.annotate.judges import code_judge
from swiftarena.annotate.labeler import (
    Accepted,
    Attempt,
    Failed,
    Labeler,
    Rejected,
    Unvalidated,
)
from swiftarena.components import build
from swiftarena.testing import ScriptedBackend
from swiftarena.types import Message, PromptResponse, Usage

ITEM = PromptResponse(
    id="tides-1",
    prompt=[Message.user("Why are there tides?")],
    response="The moon's gravity pulls on the oceans.",
)


class Summary(BaseModel):
    summary: str


class Summarizer(LLMAnnotator[PromptResponse, Summary]):
    label_type = Summary
    default_instructions = "Summarize the response in one sentence."

    def build_prompt(self, item: PromptResponse) -> list[Message]:
        return [Message.user(item.response)]


class ScoreReviewer(LLMValidator[PromptResponse, Score]):
    default_instructions = "Check that the score's reason matches the response."

    def build_prompt(self, item: PromptResponse, label: Score) -> list[Message]:
        return [Message.user(f"Response: {item.response}\nReason: {label.reason}")]


class SummaryReviewer(LLMValidator[PromptResponse, Summary]):
    default_instructions = "Score how faithful the summary is to the response."

    def build_prompt(self, item: PromptResponse, label: Summary) -> list[Message]:
        return [Message.user(f"Response: {item.response}\nSummary: {label.summary}")]


def score(value: float, reason: str) -> dict[str, JsonValue]:
    return {"value": value, "reason": reason}


def llm_labeler(
    summaries: list[JsonValue],
    verdicts: list[JsonValue],
    *,
    threshold: float = 0.5,
    max_attempts: int = 3,
) -> tuple[Labeler[PromptResponse, Summary], ScriptedBackend, ScriptedBackend]:
    writer = ScriptedBackend(summaries, input_tokens=100, output_tokens=20)
    reviewer = ScriptedBackend(verdicts, input_tokens=50, output_tokens=5)
    labeler = Labeler(
        Summarizer(writer),
        SummaryReviewer(reviewer),
        threshold=threshold,
        max_attempts=max_attempts,
    )
    return labeler, writer, reviewer


@code_judge(version="1")
def mentions_moon(item: PromptResponse) -> Score:
    hit = "moon" in item.response.lower()
    return Score(value=float(hit), reason="mentions the moon" if hit else "no moon")


@code_judge(version="1")
def needs_reference(item: PromptResponse) -> Score:
    if item.reference is None:
        raise Undecidable("no reference to compare against")
    return Score(value=1.0, reason="has a reference")


@code_judge(version="1")
def buggy(item: PromptResponse) -> Score:
    raise KeyError("a bug, not an item problem")


@code_judge(version="1")
def slow(item: PromptResponse) -> Score:
    time.sleep(0.2)
    return Score(value=1.0, reason="slow but fine")


async def test_retry_prompt_carries_the_previous_answer_and_the_critique() -> None:
    labeler, writer, _ = llm_labeler(
        [{"summary": "Tides happen."}, {"summary": "The moon's gravity causes tides."}],
        [score(0.2, "It never says what causes tides."), score(0.9, "Faithful.")],
    )

    await labeler.label(ITEM)

    first, second = writer.calls
    assert second[: len(first)] == first
    previous_answer, critique = second[len(first) :]
    assert previous_answer == Message.assistant('{"summary":"Tides happen."}')
    assert critique.role == "user"
    assert isinstance(critique.content, str)
    assert "It never says what causes tides." in critique.content


async def test_accepted_on_the_first_attempt() -> None:
    labeler, _, _ = llm_labeler([{"summary": "Gravity."}], [score(0.8, "Good.")])

    record = await labeler.label(ITEM)

    assert record == Accepted(
        item_id="tides-1",
        label={"summary": "Gravity."},
        validation=Score(value=0.8, reason="Good."),
        usage=Usage(input_tokens=150, output_tokens=25),
    )


async def test_accepted_after_a_retry_keeps_the_rejected_attempt() -> None:
    labeler, _, _ = llm_labeler(
        [{"summary": "Tides."}, {"summary": "Gravity."}], [score(0.1, "Vague."), score(0.5, "Ok.")]
    )

    record = await labeler.label(ITEM)

    assert isinstance(record, Accepted)
    assert record.label == {"summary": "Gravity."}
    assert record.previous_attempts == [
        Attempt(label={"summary": "Tides."}, validation=Score(value=0.1, reason="Vague."))
    ]


async def test_rejected_after_every_attempt_fails_validation() -> None:
    labeler, writer, _ = llm_labeler(
        [{"summary": "A"}, {"summary": "B"}, {"summary": "C"}],
        [score(0.1, "no"), score(0.2, "no"), score(0.3, "still no")],
        max_attempts=3,
    )

    record = await labeler.label(ITEM)

    assert isinstance(record, Rejected)
    assert record.label == {"summary": "C"}
    assert record.validation == Score(value=0.3, reason="still no")
    assert [attempt.label for attempt in record.previous_attempts] == [
        {"summary": "A"},
        {"summary": "B"},
    ]
    assert len(writer.calls) == 3


async def test_usage_sums_every_model_call() -> None:
    labeler, _, _ = llm_labeler(
        [{"summary": "A"}, {"summary": "B"}], [score(0.1, "no"), score(0.9, "yes")]
    )

    record = await labeler.label(ITEM)

    assert record.usage == Usage(input_tokens=2 * (100 + 50), output_tokens=2 * (20 + 5))


async def test_a_judge_without_validator_gives_unvalidated_with_zero_usage() -> None:
    record = await Labeler(mentions_moon).label(ITEM)

    assert record == Unvalidated(
        item_id="tides-1",
        label={"value": 1.0, "reason": "mentions the moon", "breakdown": {}},
        usage=Usage(),
    )


async def test_item_error_becomes_failed() -> None:
    record = await Labeler(needs_reference).label(ITEM)

    assert isinstance(record, Failed)
    assert record.error.startswith("Undecidable")


async def test_model_output_that_never_parses_becomes_failed() -> None:
    labeler, _, _ = llm_labeler(["not json"], [score(1.0, "unused")])

    record = await labeler.label(ITEM)

    assert isinstance(record, Failed)
    assert record.error.startswith("OutputParseError")
    assert record.input_digest is None


async def test_a_deterministic_undecidable_failure_holds_for_its_input() -> None:
    first = await Labeler(needs_reference).label(ITEM)
    again = await Labeler(needs_reference).label(ITEM)
    edited = await Labeler(needs_reference).label(ITEM.model_copy(update={"response": "Wind."}))

    assert isinstance(first, Failed) and isinstance(again, Failed) and isinstance(edited, Failed)
    assert first.input_digest is not None
    assert first.input_digest == again.input_digest != edited.input_digest


async def test_other_exceptions_stop_the_run() -> None:
    with pytest.raises(KeyError):
        await Labeler(buggy).label(ITEM)


def test_deterministic_annotator_cannot_retry_with_a_validator() -> None:
    reviewer = ScoreReviewer(ScriptedBackend([score(1.0, "ok")]))

    with pytest.raises(ValueError):
        Labeler(mentions_moon, reviewer, max_attempts=2)
    Labeler(mentions_moon, reviewer, max_attempts=1)
    Labeler(mentions_moon, max_attempts=3)


async def test_replaying_with_the_journal_makes_no_calls_and_yields_the_same_record() -> None:
    labeler, writer, reviewer = llm_labeler(
        [{"summary": "A"}, {"summary": "B"}], [score(0.1, "no"), score(0.9, "yes")]
    )
    journal = InMemoryJournal()
    first = await labeler.label(ITEM, journal)
    calls = len(writer.calls), len(reviewer.calls)

    replayed = await labeler.label(ITEM, journal)

    assert replayed == first
    assert (len(writer.calls), len(reviewer.calls)) == calls


def test_fingerprint_follows_the_config() -> None:
    labeler, _, _ = llm_labeler([{"summary": "A"}], [score(1.0, "ok")])
    same, _, _ = llm_labeler([{"summary": "A"}], [score(1.0, "ok")])
    stricter, _, _ = llm_labeler([{"summary": "A"}], [score(1.0, "ok")], threshold=0.8)
    other_instructions = Labeler(
        Summarizer(ScriptedBackend([{"summary": "A"}]), instructions="Be terse."),
        labeler.validator,
    )

    assert labeler.fingerprint == same.fingerprint
    assert build(labeler.spec()).fingerprint == labeler.fingerprint
    assert stricter.fingerprint != labeler.fingerprint
    assert other_instructions.fingerprint != labeler.fingerprint


def test_fingerprint_changes_with_a_judge_version() -> None:
    bumped = code_judge(version="2")(mentions_moon.function)

    assert Labeler(bumped).fingerprint != Labeler(mentions_moon).fingerprint


def test_fingerprint_changes_with_a_model_backed_version(monkeypatch: pytest.MonkeyPatch) -> None:
    labeler, _, _ = llm_labeler([{"summary": "A"}], [score(1.0, "ok")])
    before = labeler.fingerprint

    monkeypatch.setattr(Summarizer, "version", "2")

    assert labeler.fingerprint != before


async def test_blocking_code_judges_run_off_the_event_loop() -> None:
    items = [ITEM.model_copy(update={"id": f"slow-{n}"}) for n in range(4)]
    labeler = Labeler(slow)

    start = time.perf_counter()
    records = await asyncio.gather(*(labeler.label(item) for item in items))
    elapsed = time.perf_counter() - start

    assert all(isinstance(record, Unvalidated) for record in records)
    assert elapsed < 0.4
