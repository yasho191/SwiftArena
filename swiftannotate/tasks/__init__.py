"""Ready-made tasks built from the core components."""

from swiftannotate.tasks.text import (
    Classification,
    ClassificationValidator,
    RubricJudge,
    TextClassifier,
    exact_match,
    follows_constraints,
    json_valid,
    prompt_responses,
    regex_answer,
)

__all__ = [
    "Classification",
    "ClassificationValidator",
    "RubricJudge",
    "TextClassifier",
    "exact_match",
    "follows_constraints",
    "json_valid",
    "prompt_responses",
    "regex_answer",
]
