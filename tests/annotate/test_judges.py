import os
import random
from collections.abc import Callable
from pathlib import Path

import pytest

from swiftarena.annotate.annotators import RunContext, Score
from swiftarena.annotate.judges import CodeJudge, code_judge
from swiftarena.annotate.labeler import Labeler
from swiftarena.annotate.runner import label_dataset
from swiftarena.annotate.stores import RunDirectory
from swiftarena.annotate.testing import assert_deterministic
from swiftarena.components import ComponentSpec, build
from swiftarena.types import Item, Output


class Answer(Item):
    text: str


ITEMS = [Answer(id=str(n), text=f"answer {n}") for n in range(5)]


@code_judge(version="1")
def longer_than(item: Answer, *, words: int = 1) -> Score:
    count = len(item.text.split())
    return Score(value=float(count > words), reason=f"{count} words")


@code_judge(version="1")
def coin_flip(item: Answer) -> Score:
    return Score(value=random.random(), reason="random")


@code_judge(version="1", run_in="process")
def worker_pid(item: Answer) -> Score:
    return Score(value=1.0, reason=str(os.getpid()))


def positive_words(*, words: int) -> None:
    if words < 1:
        raise ValueError("words must be at least 1")


@code_judge(version="1", check_options=positive_words)
def at_least(item: Answer, *, words: int = 0) -> Score:
    count = len(item.text.split())
    return Score(value=float(count >= words), reason=f"{count} words")


def plain_function(item: Answer) -> Score:
    return Score(value=1.0, reason="not decorated")


async def test_code_judge_returns_its_score_with_zero_usage() -> None:
    output = await longer_than.annotate(ITEMS[0], RunContext("0"))

    assert output == Output(Score(value=1.0, reason="2 words"))
    assert longer_than.deterministic


async def test_options_reach_the_function_as_keyword_arguments() -> None:
    strict = longer_than.with_options(words=5)

    assert strict(ITEMS[0]) == Score(value=0.0, reason="2 words")
    assert longer_than(ITEMS[0]).value == 1.0


def test_unknown_options_fail_when_configured() -> None:
    with pytest.raises(TypeError):
        longer_than.with_options(characters=5)


def test_a_judge_checks_its_options_when_they_are_set() -> None:
    with pytest.raises(ValueError):
        at_least.with_options(words=0)
    with pytest.raises(ValueError):
        build(
            ComponentSpec(
                type="code_judge",
                version="1",
                params={"function": f"{__name__}:at_least", "options": {"words": 0}},
            )
        )


def test_an_unconfigured_judge_refuses_to_score() -> None:
    with pytest.raises(ValueError):
        at_least(ITEMS[0])

    assert at_least.with_options(words=2)(ITEMS[0]) == Score(value=1.0, reason="2 words")


async def test_an_unconfigured_judge_fails_before_a_run_claims_a_store(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        await label_dataset(Labeler(at_least), ITEMS, RunDirectory(tmp_path / "run"))
    assert not (tmp_path / "run").exists()


async def test_process_judges_run_in_another_process() -> None:
    output = await worker_pid.annotate(ITEMS[0], RunContext("0"))

    assert output.value.reason != str(os.getpid())


async def test_assert_deterministic_passes_a_pure_judge() -> None:
    await assert_deterministic(longer_than, ITEMS)


async def test_assert_deterministic_fails_a_judge_that_reads_randomness() -> None:
    with pytest.raises(AssertionError):
        await assert_deterministic(coin_flip, ITEMS)


def test_spec_names_the_function_version_and_options() -> None:
    spec = longer_than.with_options(words=3).spec()

    assert spec == ComponentSpec(
        type="code_judge",
        version="1",
        params={"function": f"{__name__}:longer_than", "options": {"words": 3}},
        runtime={"run_in": "thread"},
    )
    assert build(spec)(ITEMS[0]) == Score(value=0.0, reason="2 words")


def test_build_refuses_a_spec_from_another_judge_version() -> None:
    spec = CodeJudge(longer_than.function, version="0").spec()

    with pytest.raises(ValueError, match="version"):
        build(spec)


@pytest.mark.parametrize(
    "judge",
    [
        longer_than,
        longer_than.with_options(words=5),
        worker_pid,
        CodeJudge(longer_than.function, version="1", run_in="process").with_options(words=5),
    ],
    ids=["decorated", "with-options", "process", "constructed"],
)
def test_every_public_construction_rebuilds_from_its_spec(judge: CodeJudge[Answer]) -> None:
    rebuilt = build(judge.spec())

    assert (rebuilt.run_in, rebuilt.options) == (judge.run_in, judge.options)
    assert rebuilt(ITEMS[0]) == judge(ITEMS[0])


async def test_a_constructed_process_judge_keeps_its_options_in_the_worker() -> None:
    judge: CodeJudge[Answer] = CodeJudge(longer_than.function, version="1", run_in="process")

    output = await judge.with_options(words=5).annotate(ITEMS[0], RunContext("0"))

    assert output.value == Score(value=0.0, reason="2 words")


@pytest.mark.parametrize(
    "function",
    [plain_function, lambda item: Score(value=1.0, reason="lambda")],
    ids=["undecorated", "lambda"],
)
async def test_a_judge_no_spec_can_rebuild_fails_before_a_run_claims_a_store(
    function: Callable[[Answer], Score], tmp_path: Path
) -> None:
    judge: CodeJudge[Answer] = CodeJudge(function, version="1")

    with pytest.raises(TypeError):
        await label_dataset(Labeler(judge), ITEMS, RunDirectory(tmp_path / "run"), progress=False)
    assert not (tmp_path / "run").exists()
