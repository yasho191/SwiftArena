"""The evaluators' rulebook, by version: what every campaign under it is judged by."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated

from pydantic import (
    Field,
    PositiveFloat,
    PositiveInt,
)

from swiftarena.records import HfRepoField, Record, TextField

# The version of the evaluators that judges new campaigns; a campaign keeps its own once started.
EVALUATOR_VERSION = "1"


class EvaluatorRules(Record):
    """One version of the evaluators' rulebook: what every campaign under it is judged by.

    A campaign sets only its goal, the SLO. A win is at least `min_effect` better than the
    baseline, and beyond the device's noise bar. Every candidate runs every eval in `evals`,
    by AIPerf benchmark and Hugging Face dataset, and may score at most `max_accuracy_drop`
    below the baseline on each, as a non-inferiority bound. Paired runs stop by `max_blocks`.
    """

    version: TextField
    min_effect: PositiveFloat
    max_blocks: PositiveInt
    max_accuracy_drop: Annotated[float, Field(ge=0, lt=1)]
    evals: dict[TextField, HfRepoField] = Field(min_length=1)


# Every version the evaluators have had; a campaign keeps its own once it starts. The evals'
# dataset commits are pinned here when the accuracy stage is built.
RULES: Mapping[str, EvaluatorRules] = MappingProxyType(
    {
        "1": EvaluatorRules(
            version="1",
            min_effect=0.03,
            max_blocks=8,
            max_accuracy_drop=0.01,
            evals={
                "gsm8k": "openai/gsm8k",
                "mmlu_pro": "TIGER-Lab/MMLU-Pro",
                "math_500": "HuggingFaceH4/MATH-500",
            },
        )
    }
)
