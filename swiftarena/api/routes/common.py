"""What every route group shares: its error responses and the request headers it reads."""

from typing import Annotated, Any

from fastapi import Header

from swiftarena.api.models.common import PROBLEM_MEDIA_TYPE, Problem

IdempotencyKey = Annotated[str | None, Header(max_length=200, alias="Idempotency-Key")]


# RFC 9110's reason phrases. FastAPI would take them from `http.HTTPStatus`, whose phrase for 422
# changed in Python 3.13, so the committed contract would differ by Python version.
_REASONS = {
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    412: "Precondition Failed",
    422: "Unprocessable Content",
    428: "Precondition Required",
}


def problems(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """The OpenAPI responses for `statuses`, each a problem."""
    return {
        code: {
            "model": Problem,
            "description": _REASONS[code],
            "content": {PROBLEM_MEDIA_TYPE: {}},
        }
        for code in statuses
    }
