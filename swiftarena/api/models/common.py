"""The shapes every route shares: errors as problem details, and pages of results."""

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_BASE = "https://swiftarena.dev/problems/"


class FieldError(BaseModel):
    """One problem with one field of a request, named by its dotted path."""

    model_config = ConfigDict(frozen=True)

    field: str = Field(examples=["goal.min_effect"])
    message: str


class Problem(BaseModel):
    """Every error response: an RFC 9457 problem, with the fields a request got wrong."""

    model_config = ConfigDict(frozen=True)

    type: str = Field(examples=[PROBLEM_BASE + "campaign-frozen"])
    title: str
    status: int
    detail: str | None = None
    errors: list[FieldError] = []


class Page(BaseModel, Generic[T]):
    """One page of a list; pass `next_cursor` back as `cursor` for the next page."""

    model_config = ConfigDict(frozen=True)

    items: list[T]
    next_cursor: str | None
