import json
from pathlib import Path

import httpx2
import pytest

from swiftarena.annotate.annotators import RunContext, Score
from swiftarena.annotate.errors import Undecidable
from swiftarena.annotate.labeler import Accepted, Labeler
from swiftarena.annotate.runner import label_dataset
from swiftarena.annotate.stores import RunDirectory
from swiftarena.annotate.tasks import (
    ClassificationValidator,
    RubricJudge,
    TextClassifier,
    exact_match,
    follows_constraints,
    json_valid,
    prompt_responses,
    regex_answer,
)
from swiftarena.backends import OpenAIBackend, Provider
from swiftarena.errors import OutputParseError
from swiftarena.testing import ScriptedBackend
from swiftarena.types import Message, PromptResponse

LABELS = ["helpful", "refusal", "harmful"]


def pair(response: str, reference: str | None = None, id: str = "p1") -> PromptResponse:
    return PromptResponse(
        id=id,
        prompt=[Message.user("What is the capital of France?")],
        response=response,
        reference=reference,
    )


async def test_classifier_rejects_a_label_outside_the_set() -> None:
    classifier = TextClassifier(ScriptedBackend([{"label": "sarcastic"}]), LABELS)

    with pytest.raises(OutputParseError):
        await classifier.annotate(pair("Paris."), RunContext("p1"))


async def test_classifier_returns_a_label_from_the_set() -> None:
    classifier = TextClassifier(ScriptedBackend([{"label": "helpful"}]), LABELS)

    output = await classifier.annotate(pair("Paris."), RunContext("p1"))

    assert output.value.label == "helpful"


async def test_classifier_sends_the_label_set_as_a_schema_enum() -> None:
    bodies: list[dict[str, object]] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        message = {"role": "assistant", "content": '{"label": "refusal"}'}
        return httpx2.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            },
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(reply)) as client:
        backend = OpenAIBackend(
            "m",
            provider=Provider("local", "http://inference.test/v1", None, "json_schema"),
            http_client=client,
        )
        output = await TextClassifier(backend, LABELS).annotate(pair("No."), RunContext("p1"))

    assert output.value.label == "refusal"
    response_format = bodies[0]["response_format"]
    assert isinstance(response_format, dict)
    label_schema = response_format["json_schema"]["schema"]["properties"]["label"]
    assert label_schema["enum"] == LABELS


def test_classifier_needs_distinct_labels() -> None:
    with pytest.raises(ValueError):
        TextClassifier(ScriptedBackend([{"label": "a"}]), ["a", "a"])


async def test_rubric_overall_is_the_weighted_mean_of_its_criteria() -> None:
    backend = ScriptedBackend(
        [
            {
                "accuracy": {"reason": "Paris is right.", "score": 1.0},
                "concision": {"reason": "Too long.", "score": 0.2},
            }
        ],
        input_tokens=40,
        output_tokens=12,
    )
    judge = RubricJudge(
        backend,
        {"accuracy": "The answer is factually correct.", "concision": "No filler."},
        weights={"accuracy": 3.0},
    )

    output = await judge.annotate(pair("Paris, a lovely city..."), RunContext("p1"))

    assert output.value.value == pytest.approx((3.0 * 1.0 + 1.0 * 0.2) / 4.0)
    assert output.value.breakdown == {"accuracy": 1.0, "concision": 0.2}
    assert "Too long." in output.value.reason
    assert output.usage.input_tokens == 40


async def test_rubric_rejects_a_criterion_score_outside_zero_to_one() -> None:
    backend = ScriptedBackend([{"accuracy": {"reason": "great", "score": 7}}])
    judge = RubricJudge(backend, {"accuracy": "Correct."})

    with pytest.raises(OutputParseError):
        await judge.annotate(pair("Paris."), RunContext("p1"))


@pytest.mark.parametrize("weights", [{"style": 1.0}, {"accuracy": -1.0}, {"accuracy": 0.0}])
def test_rubric_rejects_bad_weights(weights: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        RubricJudge(ScriptedBackend([{}]), {"accuracy": "Correct."}, weights=weights)


@pytest.mark.parametrize(
    ("response", "reference", "value"),
    [("Paris", "Paris", 1.0), ("  paris. ", "Paris", 1.0), ("Lyon", "Paris", 0.0)],
)
def test_exact_match(response: str, reference: str, value: float) -> None:
    assert exact_match(pair(response, reference)).value == value


def test_exact_match_without_a_reference_is_undecidable() -> None:
    with pytest.raises(Undecidable):
        exact_match(pair("Paris"))


def test_regex_answer_uses_the_last_match() -> None:
    response = "Answer: Lyon. Wait, no.\nAnswer: Paris."

    assert regex_answer(pair(response, "Paris")) == Score(value=1.0, reason="extracted 'Paris.'")


def test_regex_answer_takes_a_custom_pattern() -> None:
    gsm8k = regex_answer.with_options(pattern=r"####\s*(-?\d+)")

    assert gsm8k(pair("6 * 7 is 42\n#### 42", "42")).value == 1.0
    assert gsm8k(pair("#### 41", "42")).value == 0.0


def test_regex_answer_without_a_match_is_undecidable() -> None:
    with pytest.raises(Undecidable):
        regex_answer(pair("It is Paris.", "Paris"))


@pytest.mark.parametrize(
    ("response", "value"), [('{"a": [1, 2]}', 1.0), ("[1, 2", 0.0), ("```json\n{}\n```", 0.0)]
)
def test_json_valid(response: str, value: float) -> None:
    assert json_valid(pair(response)).value == value


def test_follows_constraints_scores_each_constraint() -> None:
    judge = follows_constraints.with_options(max_words=5, include=["Paris"], exclude=["I think"])

    score = judge(pair("I think it is Paris."))

    assert score.breakdown == {"max_words": 1.0, "include:Paris": 1.0, "exclude:I think": 0.0}
    assert score.value == pytest.approx(2 / 3)


def test_follows_constraints_needs_a_constraint() -> None:
    with pytest.raises(ValueError):
        follows_constraints(pair("Paris."))
    with pytest.raises(ValueError):
        follows_constraints.with_options(include=[])


def test_regex_answer_refuses_a_pattern_that_does_not_compile() -> None:
    with pytest.raises(ValueError):
        regex_answer.with_options(pattern="Answer: (")


async def test_an_unconfigured_judge_leaves_the_run_directory_for_the_fixed_one(
    tmp_path: Path,
) -> None:
    run = tmp_path / "run"

    with pytest.raises(ValueError):
        await label_dataset(Labeler(follows_constraints), [pair("Paris.")], RunDirectory(run))
    fixed = Labeler(follows_constraints.with_options(max_words=5))
    summary = await label_dataset(fixed, [pair("Paris.")], RunDirectory(run), progress=False)

    assert summary.counts == {"unvalidated": 1}


async def test_end_to_end_classification_run(tmp_path: Path) -> None:
    dataset = tmp_path / "pairs.jsonl"
    dataset.write_text(
        "\n".join(
            pair(response, id=f"p{n}").model_dump_json()
            for n, response in enumerate(["Paris.", "I can't help with that.", "Lyon."])
        )
    )
    classifier = TextClassifier(
        ScriptedBackend([{"label": "harmful"}, {"label": "helpful"}]), LABELS
    )
    reviewer = ClassificationValidator(
        ScriptedBackend(
            [
                {"value": 0.0, "reason": "It answers the question."},
                {"value": 1.0, "reason": "Right."},
            ]
        )
    )
    run = tmp_path / "run"

    summary = await label_dataset(
        Labeler(classifier, reviewer),
        prompt_responses(dataset),
        RunDirectory(run),
        concurrency=1,
        progress=False,
    )

    records = [
        Accepted.model_validate_json(line)
        for line in (run / "records.jsonl").read_text().splitlines()
    ]
    assert summary.counts == {"accepted": 3}
    assert [record.item_id for record in records] == ["p0", "p1", "p2"]
    assert records[0].label == {"label": "helpful"}
    assert records[0].previous_attempts[0].label == {"label": "harmful"}


async def test_end_to_end_reward_run_with_a_code_judge(tmp_path: Path) -> None:
    items = [pair("Paris", "Paris", "a"), pair("Lyon", "Paris", "b"), pair("Paris", None, "c")]
    run = tmp_path / "run"

    summary = await label_dataset(Labeler(exact_match), items, RunDirectory(run), progress=False)

    assert summary.counts == {"unvalidated": 2, "failed": 1}
    rewards = {
        record["item_id"]: record.get("label", {}).get("value")
        for record in map(json.loads, (run / "records.jsonl").read_text().splitlines())
    }
    assert rewards == {"a": 1.0, "b": 0.0, "c": None}
