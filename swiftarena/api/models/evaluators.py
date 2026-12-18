"""The evaluator resource: what a client sends to create one, and what it reads."""

from pydantic import AwareDatetime, Field

from swiftarena.evaluators.records import Evaluator as EvaluatorRecord


class EvaluatorCreate(EvaluatorRecord):
    """The body that creates an evaluator. Unknown fields are refused, and a name is taken
    once: an evaluator never changes, so a campaign's rules can't change under it."""


class Evaluator(EvaluatorRecord):
    """An evaluator as the API returns it."""

    created_by: str | None = Field(description="Who created it; null for a built-in evaluator.")
    created_at: AwareDatetime | None = Field(description="Null for a built-in evaluator.")
