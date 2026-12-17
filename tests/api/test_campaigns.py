import copy
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi import Request
from samples import definition

from swiftarena.api import MemoryCampaignService, Principal, create_app
from swiftarena.api.errors import InvalidTransition, Unauthenticated
from swiftarena.api.models import CampaignCreate
from swiftarena.records import CampaignId, TeamId

TEAM = TeamId("inference")
PRINCIPALS = {
    "member": Principal(subject="ana", kind="person", roles={TEAM: "member"}),
    "viewer": Principal(subject="bo", kind="person", roles={TEAM: "viewer"}),
    "outsider": Principal(subject="cy", kind="person", roles={TeamId("research"): "admin"}),
    "pod": Principal(subject="pod-1", kind="pod", roles={TEAM: "admin"}),
    "reader-client": Principal(
        subject="ci", kind="client", roles={TEAM: "member"}, scopes=frozenset({"campaigns:read"})
    ),
    "writer-client": Principal(
        subject="evolve",
        kind="client",
        roles={TEAM: "member"},
        scopes=frozenset({"campaigns:read", "campaigns:write"}),
    ),
}


async def authenticate(request: Request) -> Principal:
    name = request.headers.get("X-Test-Principal")
    if name not in PRINCIPALS:
        raise Unauthenticated()
    return PRINCIPALS[name]


class Clock:
    def __init__(self) -> None:
        self.moment = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.moment += timedelta(seconds=1)
        return self.moment


@pytest.fixture
def service() -> MemoryCampaignService:
    return MemoryCampaignService(now=Clock())


@pytest.fixture
async def api(service: MemoryCampaignService) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_app(service, authenticate=authenticate)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://api") as client:
        client.headers["X-Test-Principal"] = "member"
        yield client


def as_(name: str) -> dict[str, str]:
    return {"X-Test-Principal": name}


async def created(api: httpx2.AsyncClient, who: str = "member", **changes: Any) -> dict[str, Any]:
    response = await api.post("/v1/campaigns", json={**definition(), **changes}, headers=as_(who))
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def problem(response: httpx2.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"https://swiftarena.dev/problems/{slug}"
    assert body["status"] == status
    return body


async def test_with_no_authentication_configured_every_request_is_refused(
    service: MemoryCampaignService,
) -> None:
    app = create_app(service)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://api"
    ) as client:
        response = await client.get("/v1/campaigns")

    problem(response, 401, "unauthenticated")
    assert response.headers["www-authenticate"] == "Bearer"


async def test_create_returns_a_draft_with_its_location_and_etag(api: httpx2.AsyncClient) -> None:
    response = await api.post("/v1/campaigns", json=definition())

    body = response.json()
    assert response.status_code == 201
    assert response.headers["location"] == f"/v1/campaigns/{body['id']}"
    assert response.headers["etag"] == '"1"'
    assert (body["state"], body["evaluator"], body["revision"]) == ("draft", "1", 1)
    assert body["started_at"] is None
    assert len(body["fingerprint"]) == 64


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        (
            {"goal": {"kind": "latency", "slos": {}}},
            "goal.latency.slos",
        ),
        (
            {"researchers": [{"agent": "openhands", "model": "m", "instructions": "x"}]},
            "researchers.0.agent",
        ),
        ({"surprise": True}, "surprise"),
        ({"evaluator": "7"}, "evaluator"),
    ],
    ids=["no-slo", "researcher-agent", "unknown", "unknown-evaluator"],
)
async def test_a_bad_create_names_the_field(
    api: httpx2.AsyncClient, changes: dict[str, Any], field: str
) -> None:
    response = await api.post("/v1/campaigns", json={**definition(), **changes})

    body = problem(response, 422, "validation-failed")
    assert field in [error["field"] for error in body["errors"]]


@pytest.mark.parametrize("who", ["viewer", "outsider", "pod", "reader-client"])
async def test_only_a_member_with_the_write_scope_creates(
    api: httpx2.AsyncClient, who: str
) -> None:
    problem(await api.post("/v1/campaigns", json=definition(), headers=as_(who)), 403, "forbidden")


async def test_a_client_with_the_write_scope_creates(api: httpx2.AsyncClient) -> None:
    response = await api.post("/v1/campaigns", json=definition(), headers=as_("writer-client"))

    assert response.status_code == 201


async def test_a_retried_create_with_its_key_returns_the_first_campaign(
    api: httpx2.AsyncClient, service: MemoryCampaignService
) -> None:
    key = {"Idempotency-Key": "launch-1"}
    first = await api.post("/v1/campaigns", json=definition(), headers=key)
    again = await api.post("/v1/campaigns", json=definition(), headers=key)
    other = await api.post("/v1/campaigns", json={**definition(), "name": "x"}, headers=key)

    assert again.json()["id"] == first.json()["id"]
    assert len(service.campaigns) == 1
    problem(other, 422, "idempotency-conflict")


async def test_read_returns_the_campaign_and_its_etag(api: httpx2.AsyncClient) -> None:
    campaign = await created(api)

    response = await api.get(f"/v1/campaigns/{campaign['id']}", headers=as_("viewer"))

    assert response.json() == campaign
    assert response.headers["etag"] == '"1"'


async def test_reading_another_teams_campaign_is_forbidden(api: httpx2.AsyncClient) -> None:
    campaign = await created(api)

    problem(
        await api.get(f"/v1/campaigns/{campaign['id']}", headers=as_("outsider")), 403, "forbidden"
    )


async def test_an_unknown_campaign_is_not_found(api: httpx2.AsyncClient) -> None:
    problem(await api.get("/v1/campaigns/cmp-01JF0000000000000000000000"), 404, "not-found")


async def test_an_unknown_route_is_a_problem_too(api: httpx2.AsyncClient) -> None:
    problem(await api.get("/v1/nowhere"), 404, "not-found")


async def test_the_list_holds_only_campaigns_the_caller_may_read(
    api: httpx2.AsyncClient, service: MemoryCampaignService
) -> None:
    mine = await created(api)
    await created(api, "outsider", team="research", name="theirs")

    listed = (await api.get("/v1/campaigns", headers=as_("viewer"))).json()

    assert [item["id"] for item in listed["items"]] == [mine["id"]]
    assert listed["items"][0]["accelerator"] == "H100"


async def test_the_list_pages_with_a_cursor_and_filters_by_state(api: httpx2.AsyncClient) -> None:
    ids = [(await created(api, name=f"c{n}"))["id"] for n in range(3)]
    await api.post(f"/v1/campaigns/{ids[1]}/start")

    first = (await api.get("/v1/campaigns", params={"limit": 2})).json()
    second = (await api.get("/v1/campaigns", params={"cursor": first["next_cursor"]})).json()
    drafts = (await api.get("/v1/campaigns", params={"state": "draft"})).json()

    assert [item["id"] for item in first["items"]] == ids[:2]
    assert [item["id"] for item in second["items"]] == ids[2:]
    assert second["next_cursor"] is None
    assert [item["id"] for item in drafts["items"]] == [ids[0], ids[2]]


async def test_a_cursor_it_didnt_issue_is_refused(api: httpx2.AsyncClient) -> None:
    body = problem(
        await api.get("/v1/campaigns", params={"cursor": "%%%"}), 422, "validation-failed"
    )

    assert body["errors"][0]["field"] == "cursor"


async def test_a_revision_needs_the_etag_it_read(api: httpx2.AsyncClient) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"

    problem(await api.patch(url, json={"name": "renamed"}), 428, "precondition-required")
    problem(
        await api.patch(url, json={"name": "renamed"}, headers={"If-Match": '"7"'}),
        412,
        "precondition-failed",
    )
    problem(
        await api.patch(url, json={"name": "renamed"}, headers={"If-Match": "nonsense"}),
        412,
        "precondition-failed",
    )


async def test_a_draft_may_change_anything_and_gets_a_new_fingerprint(
    api: httpx2.AsyncClient,
) -> None:
    campaign = await created(api)
    goal = {**campaign["goal"], "slos": {"ttft_p99_ms": 400}}

    response = await api.patch(
        f"/v1/campaigns/{campaign['id']}", json={"goal": goal}, headers={"If-Match": '"1"'}
    )

    body = response.json()
    assert response.status_code == 200
    assert response.headers["etag"] == '"2"'
    assert body["goal"]["slos"] == {"ttft_p99_ms": 400}
    assert body["fingerprint"] != campaign["fingerprint"]
    assert body["updated_at"] > campaign["updated_at"]


async def test_a_started_campaign_may_change_only_its_name_and_budget(
    api: httpx2.AsyncClient,
) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"
    started = await api.post(f"{url}/start")
    budget = {**campaign["budget"], "device_hours": 80}

    renamed = await api.patch(
        url,
        json={"name": "renamed", "budget": budget},
        headers={"If-Match": started.headers["etag"]},
    )
    goal = {**campaign["goal"], "slos": {"ttft_p99_ms": 400}}
    workload = copy.deepcopy(campaign["workload"]) | {"requests_per_point": 2000}
    frozen = await api.patch(
        url,
        json={"goal": goal, "workload": workload},
        headers={"If-Match": renamed.headers["etag"]},
    )

    assert renamed.status_code == 200
    assert renamed.json()["fingerprint"] == campaign["fingerprint"]
    body = problem(frozen, 409, "campaign-frozen")
    assert sorted(error["field"] for error in body["errors"]) == ["goal", "workload"]


async def test_a_bad_revision_names_the_field(api: httpx2.AsyncClient) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"

    bad_budget = await api.patch(
        url, json={"budget": {"device_hours": -1}}, headers={"If-Match": '"1"'}
    )
    null = await api.patch(url, json={"plugin": None}, headers={"If-Match": '"1"'})
    team = await api.patch(url, json={"team": "research"}, headers={"If-Match": '"1"'})

    assert "budget.device_hours" in [
        e["field"] for e in problem(bad_budget, 422, "validation-failed")["errors"]
    ]
    assert problem(null, 422, "validation-failed")["errors"][0]["field"] == "plugin"
    assert problem(team, 422, "validation-failed")["errors"][0]["field"] == "team"


async def test_a_campaign_moves_through_its_states(
    api: httpx2.AsyncClient, service: MemoryCampaignService
) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"
    states = []

    started = await api.post(f"{url}/start")
    states.append(started.json()["state"])
    await service.advance(CampaignId(campaign["id"]), "running")
    for action in ("pause", "resume", "stop"):
        response = await api.post(f"{url}/{action}")
        assert response.status_code == 202, response.text
        states.append(response.json()["state"])
    await service.advance(CampaignId(campaign["id"]), "stopped")

    assert states == ["baselining", "paused", "running", "stopping"]
    assert started.json()["started_at"] is not None
    assert (await api.get(url)).json()["state"] == "stopped"


@pytest.mark.parametrize(
    ("first", "then"),
    [("start", "start"), ("start", "pause"), ("start", "resume"), (None, "stop")],
    ids=["start-twice", "pause-baselining", "resume-baselining", "stop-draft"],
)
async def test_an_action_from_the_wrong_state_is_refused(
    api: httpx2.AsyncClient, first: str | None, then: str
) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"
    if first:
        await api.post(f"{url}/{first}")

    problem(await api.post(f"{url}/{then}"), 409, "invalid-transition")


async def test_an_action_with_a_stale_etag_is_refused(api: httpx2.AsyncClient) -> None:
    campaign = await created(api)

    response = await api.post(f"/v1/campaigns/{campaign['id']}/start", headers={"If-Match": '"9"'})

    problem(response, 412, "precondition-failed")


@pytest.mark.parametrize("who", ["viewer", "pod", "reader-client"])
async def test_only_writers_move_a_campaign(api: httpx2.AsyncClient, who: str) -> None:
    campaign = await created(api)

    problem(
        await api.post(f"/v1/campaigns/{campaign['id']}/start", headers=as_(who)), 403, "forbidden"
    )


async def test_the_platform_moves_only_along_its_own_edges(service: MemoryCampaignService) -> None:
    body = CampaignCreate.model_validate(definition())
    campaign = await service.create(body, caller="ana", idempotency_key=None)

    with pytest.raises(InvalidTransition, match="from draft to running"):
        await service.advance(campaign.id, "running")


async def test_a_started_campaign_keeps_its_evaluator(
    api: httpx2.AsyncClient, service: MemoryCampaignService, retired_evaluator: str
) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"
    await api.post(f"{url}/start")
    stored = service.campaigns[CampaignId(campaign["id"])]
    service.campaigns[stored.id] = stored.model_copy(update={"evaluator": retired_evaluator})

    response = await api.patch(
        url, json={"name": "renamed"}, headers={"If-Match": f'"{stored.revision}"'}
    )

    assert response.status_code == 200, response.text
    assert response.json()["evaluator"] == retired_evaluator


async def test_a_draft_on_a_retired_evaluator_starts_only_once_moved_to_the_current(
    api: httpx2.AsyncClient, service: MemoryCampaignService, retired_evaluator: str
) -> None:
    campaign = await created(api)
    url = f"/v1/campaigns/{campaign['id']}"
    stored = service.campaigns[CampaignId(campaign["id"])]
    service.campaigns[stored.id] = stored.model_copy(update={"evaluator": retired_evaluator})

    renamed = await api.patch(
        url, json={"name": "renamed"}, headers={"If-Match": f'"{stored.revision}"'}
    )
    refused = await api.post(f"{url}/start")
    moved = await api.patch(
        url, json={"evaluator": "1"}, headers={"If-Match": f'"{stored.revision + 1}"'}
    )
    started = await api.post(f"{url}/start")

    assert renamed.json()["evaluator"] == retired_evaluator
    assert "set evaluator to '1'" in problem(refused, 409, "invalid-transition")["detail"]
    assert moved.json()["evaluator"] == "1"
    assert moved.json()["fingerprint"] != renamed.json()["fingerprint"]
    assert started.json()["state"] == "baselining"
