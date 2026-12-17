"""What a campaign may choose of its evaluation, and the rules the evaluators judge it by."""

from typing import Annotated, Literal

from pydantic import Field, PositiveInt

from swiftarena.records import Record

# The AIPerf accuracy benchmarks a campaign may be judged on. Each fixes its Hugging Face
# dataset, split, prompt, and grader, so scores stay comparable with the published references.
# Left out: aime, aime24, aime25, and gpqa_diamond have 30 to 198 problems, too few to detect
# a one-point drop; lcb_codegeneration runs its dataset's loading script and the model's code.
AccuracyBenchmark = Literal["gsm8k", "math_500", "mmlu", "mmlu_pro", "hellaswag", "bigbench"]


class Evaluator(Record):
    """What a campaign chooses of its evaluation: the accuracy eval every candidate runs."""

    accuracy: AccuracyBenchmark = "gsm8k"


class EvaluatorRules(Record):
    """The rules every campaign is judged by; a campaign sets only its goal, the SLO.

    A win is at least `min_effect` better than the baseline, and beyond the device's noise
    bar. A candidate may score at most `max_accuracy_drop` below the baseline on the
    campaign's accuracy eval, as a non-inferiority bound. Paired runs stop by `max_blocks`.
    """

    min_effect: Annotated[float, Field(gt=0, lt=1)]
    max_blocks: Annotated[PositiveInt, Field(le=64)]
    max_accuracy_drop: Annotated[float, Field(ge=0, lt=1)]


# Each stage report records the rules that judged it, so a change here never rewrites a verdict.
RULES = EvaluatorRules(min_effect=0.03, max_blocks=8, max_accuracy_drop=0.01)
