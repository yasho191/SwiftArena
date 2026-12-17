"""The campaign routes: create, list, read, revise, and move a campaign through its states."""

from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request, Response, status

from swiftarena.api.auth import Caller
from swiftarena.api.errors import PreconditionFailed, PreconditionRequired
from swiftarena.api.models.campaigns import (
    Campaign,
    CampaignCreate,
    CampaignSummary,
    CampaignUpdate,
)
from swiftarena.api.models.common import PROBLEM_MEDIA_TYPE, Page, Problem
from swiftarena.api.services.campaigns import MAX_PAGE, Action, CampaignService
from swiftarena.campaigns.records import CampaignState
from swiftarena.records import TeamId


def _problems(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_MEDIA_TYPE: {}}} for code in statuses}


router = APIRouter(prefix="/v1/campaigns", tags=["campaigns"], responses=_problems(401, 403))

IdempotencyKey = Annotated[str | None, Header(max_length=200, alias="Idempotency-Key")]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _service(request: Request) -> CampaignService:
    service: CampaignService = request.app.state.campaigns
    return service


def etag(revision: int) -> str:
    return f'"{revision}"'


def _revision(if_match: str) -> int:
    value = if_match.strip()
    if value.startswith('"') and value.endswith('"') and value[1:-1].isdigit():
        return int(value[1:-1])
    raise PreconditionFailed(f"If-Match {if_match!r} is not an ETag this API issued")


def _with_etag(response: Response, campaign: Campaign) -> Campaign:
    response.headers["ETag"] = etag(campaign.revision)
    return campaign


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses=_problems(422),
    summary="Create a draft campaign",
)
async def create_campaign(
    body: CampaignCreate,
    caller: Caller,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> Campaign:
    caller.require(body.team, "member", "campaigns:write")
    campaign = await _service(request).create(
        body, caller=caller.subject, idempotency_key=idempotency_key
    )
    response.headers["Location"] = f"/v1/campaigns/{campaign.id}"
    return _with_etag(response, campaign)


@router.get("", summary="List the campaigns the caller may read")
async def list_campaigns(
    caller: Caller,
    request: Request,
    team: TeamId | None = None,
    state: CampaignState | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> Page[CampaignSummary]:
    teams = caller.readable()
    if team is not None:
        teams = [readable for readable in teams if readable == team]
    return await _service(request).list(teams=teams, state=state, cursor=cursor, limit=limit)


@router.get("/{campaign_id}", responses=_problems(404), summary="Read a campaign")
async def get_campaign(
    campaign_id: str, caller: Caller, request: Request, response: Response
) -> Campaign:
    campaign = await _service(request).get(campaign_id)
    caller.require(campaign.team, "viewer", "campaigns:read")
    return _with_etag(response, campaign)


@router.patch(
    "/{campaign_id}",
    responses=_problems(404, 409, 412, 422, 428),
    summary="Revise a campaign; each field given replaces that field whole",
)
async def update_campaign(
    campaign_id: str,
    body: CampaignUpdate,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: IfMatch = None,
) -> Campaign:
    service = _service(request)
    current = await service.get(campaign_id)
    caller.require(current.team, "member", "campaigns:write")
    if if_match is None:
        raise PreconditionRequired()
    campaign = await service.update(campaign_id, body, revision=_revision(if_match))
    return _with_etag(response, campaign)


async def _act(
    action: Action,
    campaign_id: str,
    caller: Caller,
    request: Request,
    response: Response,
    if_match: str | None,
) -> Campaign:
    service = _service(request)
    current = await service.get(campaign_id)
    caller.require(current.team, "member", "campaigns:write")
    revision = None if if_match is None else _revision(if_match)
    return _with_etag(response, await service.act(campaign_id, action, revision=revision))


_ACTION_RESPONSES = _problems(404, 409, 412)


@router.post(
    "/{campaign_id}/start",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ACTION_RESPONSES,
    summary="Start a draft campaign: freeze what it registered and measure its baseline",
)
async def start_campaign(
    campaign_id: str, caller: Caller, request: Request, response: Response, if_match: IfMatch = None
) -> Campaign:
    return await _act("start", campaign_id, caller, request, response, if_match)


@router.post(
    "/{campaign_id}/pause",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ACTION_RESPONSES,
    summary="Pause a running campaign: no new tasks; running ones finish",
)
async def pause_campaign(
    campaign_id: str, caller: Caller, request: Request, response: Response, if_match: IfMatch = None
) -> Campaign:
    return await _act("pause", campaign_id, caller, request, response, if_match)


@router.post(
    "/{campaign_id}/resume",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ACTION_RESPONSES,
    summary="Resume a paused campaign",
)
async def resume_campaign(
    campaign_id: str, caller: Caller, request: Request, response: Response, if_match: IfMatch = None
) -> Campaign:
    return await _act("resume", campaign_id, caller, request, response, if_match)


@router.post(
    "/{campaign_id}/stop",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_ACTION_RESPONSES,
    summary="Stop a campaign: cancel its open tasks",
)
async def stop_campaign(
    campaign_id: str, caller: Caller, request: Request, response: Response, if_match: IfMatch = None
) -> Campaign:
    return await _act("stop", campaign_id, caller, request, response, if_match)
