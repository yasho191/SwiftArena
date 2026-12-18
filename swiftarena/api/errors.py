"""Every error the API returns is a problem (RFC 9457) whose `errors` name the fields at fault."""

import re
from collections.abc import Sequence
from typing import Any, ClassVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from swiftarena.api.models.common import PROBLEM_BASE, PROBLEM_MEDIA_TYPE, FieldError, Problem

_PREFIXED = re.compile(r"(?P<field>[A-Za-z_][\w.]*): (?P<message>.+)", re.DOTALL)
_SOURCES = {"body", "query", "path", "header"}


class ApiError(Exception):
    """An error a route returns on purpose; each kind has its own status and problem type."""

    status: ClassVar[int]
    slug: ClassVar[str]
    title: ClassVar[str]

    def __init__(self, detail: str | None = None, errors: Sequence[FieldError] = ()) -> None:
        super().__init__(detail or self.title)
        self.detail = detail
        self.errors = list(errors)

    def problem(self) -> Problem:
        return Problem(
            type=PROBLEM_BASE + self.slug,
            title=self.title,
            status=self.status,
            detail=self.detail,
            errors=self.errors,
        )


class Unauthenticated(ApiError):
    status, slug, title = 401, "unauthenticated", "The request carries no valid credentials"


class Forbidden(ApiError):
    status, slug, title = 403, "forbidden", "The caller may not do this"


class NotFound(ApiError):
    status, slug, title = 404, "not-found", "There is no such resource"


class AlreadyExists(ApiError):
    status, slug, title = 409, "already-exists", "A resource with this name already exists"


class InUse(ApiError):
    status, slug, title = 409, "in-use", "Something still uses this resource"


class CampaignFrozen(ApiError):
    status, slug, title = 409, "campaign-frozen", "The campaign has started, so this can't change"


class InvalidTransition(ApiError):
    status, slug, title = 409, "invalid-transition", "The campaign's state doesn't allow this"


class PreconditionFailed(ApiError):
    status, slug, title = 412, "precondition-failed", "The campaign changed since you read it"


class Invalid(ApiError):
    status, slug, title = 422, "validation-failed", "The request is not valid"


class IdempotencyConflict(ApiError):
    status, slug, title = 422, "idempotency-conflict", "This key was used for a different request"


class PreconditionRequired(ApiError):
    status, slug, title = 428, "precondition-required", "Send If-Match with the ETag you read"


def field_errors(errors: Sequence[Any], *, drop_source: bool = False) -> list[FieldError]:
    """Pydantic's errors as field errors, using the field a validator named in its message."""
    found = []
    for error in errors:
        location = [str(part) for part in error["loc"]]
        if drop_source and location and location[0] in _SOURCES:
            location = location[1:]
        message = str(error["msg"]).removeprefix("Value error, ")
        prefixed = _PREFIXED.fullmatch(message)
        if prefixed:
            location = [*location, prefixed["field"]]
            message = prefixed["message"]
        found.append(FieldError(field=".".join(location), message=message))
    return found


def invalid(error: ValidationError) -> Invalid:
    return Invalid(errors=field_errors(error.errors()))


def _respond(problem: Problem, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        problem.model_dump(mode="json"),
        status_code=problem.status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


async def _api_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)
    headers = {"WWW-Authenticate": "Bearer"} if isinstance(error, Unauthenticated) else None
    return _respond(error.problem(), headers)


async def _request_invalid(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    return _respond(Invalid(errors=field_errors(error.errors(), drop_source=True)).problem())


async def _http_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    slug = {404: "not-found", 405: "method-not-allowed"}.get(error.status_code, "http-error")
    problem = Problem(type=PROBLEM_BASE + slug, title=str(error.detail), status=error.status_code)
    return _respond(problem)


def install(app: FastAPI) -> None:
    """Answer every error with a problem, including FastAPI's own validation and 404s."""
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _request_invalid)
    app.add_exception_handler(HTTPException, _http_error)
