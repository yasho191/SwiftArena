"""The evaluator routes: create, list, read, and delete; an evaluator never changes."""

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status

from swiftarena.api.auth import Caller
from swiftarena.api.errors import InUse
from swiftarena.api.models.common import Page
from swiftarena.api.models.evaluators import Evaluator, EvaluatorCreate
from swiftarena.api.routes.common import IdempotencyKey, problems
from swiftarena.api.services.campaigns import MAX_PAGE, CampaignService
from swiftarena.api.services.evaluators import EvaluatorService

router = APIRouter(prefix="/v1/evaluators", tags=["evaluators"], responses=problems(401, 403))


def _service(request: Request) -> EvaluatorService:
    service: EvaluatorService = request.app.state.evaluators
    return service


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses=problems(409, 422),
    summary="Create an evaluator",
)
async def create_evaluator(
    body: EvaluatorCreate,
    caller: Caller,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> Evaluator:
    caller.require_scope("evaluators:write", write=True)
    evaluator = await _service(request).create(
        body, caller=caller.subject, idempotency_key=idempotency_key
    )
    response.headers["Location"] = f"/v1/evaluators/{evaluator.name}"
    return evaluator


@router.get("", responses=problems(422), summary="List the evaluators")
async def list_evaluators(
    caller: Caller,
    request: Request,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> Page[Evaluator]:
    caller.require_scope("evaluators:read", write=False)
    return await _service(request).list(cursor=cursor, limit=limit)


@router.get("/{name}", responses=problems(404), summary="Read an evaluator")
async def get_evaluator(name: str, caller: Caller, request: Request) -> Evaluator:
    caller.require_scope("evaluators:read", write=False)
    return await _service(request).get(name)


@router.delete(
    "/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problems(404, 409),
    summary="Delete an evaluator that no campaign names",
)
async def delete_evaluator(name: str, caller: Caller, request: Request) -> None:
    caller.require_scope("evaluators:write", write=True)
    service = _service(request)
    await service.get(name)
    campaigns: CampaignService = request.app.state.campaigns
    using = await campaigns.using(name)
    if using:
        raise InUse(f"{name} judges {len(using)} campaign(s), such as {using[0]}")
    await service.delete(name)
