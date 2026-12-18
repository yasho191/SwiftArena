"""What every route group shares: its error responses and the request headers it reads."""

from typing import Annotated, Any

from fastapi import Header

from swiftarena.api.models.common import PROBLEM_MEDIA_TYPE, Problem

IdempotencyKey = Annotated[str | None, Header(max_length=200, alias="Idempotency-Key")]


def problems(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """The OpenAPI responses for `statuses`, each a problem."""
    return {code: {"model": Problem, "content": {PROBLEM_MEDIA_TYPE: {}}} for code in statuses}
