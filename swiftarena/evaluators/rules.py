"""Evaluators: what a campaign is judged by, on accuracy and on performance."""

from typing import Annotated, Literal

from pydantic import Field

from swiftarena.records import Record

# The AIPerf accuracy benchmarks an evaluator may use. Each fixes its Hugging Face dataset,
# split, prompt, and grader, so scores stay comparable with the published references.
# Left out: aime, aime24, aime25, and gpqa_diamond have 30 to 198 problems, too few to detect
# a one-point drop; lcb_codegeneration runs its dataset's loading script and the model's code.
AccuracyDataset = Literal["gsm8k", "math_500", "mmlu", "mmlu_pro", "hellaswag", "bigbench"]
EvaluatorNameField = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]

# Paired runs stop by this many ABBA blocks, for every evaluator: a cap on device time.
MAX_BLOCKS = 8


class AccuracyRule(Record):
    """The accuracy eval every candidate runs, and how far below the baseline it may score."""

    dataset: AccuracyDataset
    max_drop: Annotated[float, Field(ge=0, lt=1)] = Field(
        description="Absolute: 0.01 lets a candidate score at most 1 point below the baseline."
    )


class PerfRule(Record):
    """How much faster a candidate must be for its optimization to count."""

    min_effect: Annotated[float, Field(gt=0, lt=1)] = Field(
        description="Relative: 0.03 needs a gain of at least 3% over the baseline."
    )


class Evaluator(Record):
    """What a campaign is judged by; a campaign names one, and it never changes once made."""

    name: EvaluatorNameField
    accuracy: AccuracyRule
    perf: PerfRule


# Every campaign that leaves `evaluator` out is judged by this one.
DEFAULT_EVALUATOR = Evaluator(
    name="default",
    accuracy=AccuracyRule(dataset="gsm8k", max_drop=0.01),
    perf=PerfRule(min_effect=0.03),
)
