from typing import Any

import httpx2
import pytest
from api_samples import as_, definition, problem

from swiftarena.api import MemoryCampaignService

STRICT = {
    "name": "strict",
    "accuracy": {"dataset": "mmlu_pro", "max_drop": 0.005},
    "perf": {"min_effect": 0.05},
}


async def made(api: httpx2.AsyncClient, **changes: Any) -> dict[str, Any]:
    response = await api.post("/v1/evaluators", json={**STRICT, **changes})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_create_returns_the_evaluator_and_its_location(api: httpx2.AsyncClient) -> None:
    response = await api.post("/v1/evaluators", json=STRICT)

    body = response.json()
    assert response.status_code == 201
    assert response.headers["location"] == "/v1/evaluators/strict"
    assert {key: body[key] for key in STRICT} == STRICT
    assert (body["created_by"], body["created_at"]) == ("ana", "2026-12-17T09:00:01Z")


async def test_the_default_evaluator_is_built_in(api: httpx2.AsyncClient) -> None:
    response = await api.get("/v1/evaluators/default")

    assert response.json() == {
        "name": "default",
        "accuracy": {"dataset": "gsm8k", "max_drop": 0.02},
        "perf": {"min_effect": 0.03},
        "created_by": None,
        "created_at": None,
    }


async def test_a_name_is_taken_once_because_an_evaluator_never_changes(
    api: httpx2.AsyncClient,
) -> None:
    await made(api)

    again = await api.post("/v1/evaluators", json={**STRICT, "perf": {"min_effect": 0.01}})
    default = await api.post("/v1/evaluators", json={**STRICT, "name": "default"})

    problem(again, 409, "already-exists")
    problem(default, 409, "already-exists")
    assert (await api.get("/v1/evaluators/strict")).json()["perf"] == {"min_effect": 0.05}


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
async def test_there_is_no_way_to_change_an_evaluator(api: httpx2.AsyncClient, method: str) -> None:
    await made(api)

    response = await api.request(method, "/v1/evaluators/strict", json=STRICT)

    problem(response, 405, "method-not-allowed")


async def test_a_repeated_create_with_its_key_returns_the_first(api: httpx2.AsyncClient) -> None:
    key = {"Idempotency-Key": "make-strict"}
    first = await api.post("/v1/evaluators", json=STRICT, headers=key)
    second = await api.post("/v1/evaluators", json=STRICT, headers=key)
    other = await api.post("/v1/evaluators", json={**STRICT, "name": "other"}, headers=key)

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json() == second.json()
    problem(other, 422, "idempotency-conflict")


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"accuracy": {"dataset": "aime", "max_drop": 0.01}}, "accuracy.dataset"),
        ({"accuracy": {"dataset": "gsm8k"}}, "accuracy.max_drop"),
        ({"perf": {"min_effect": 1.5}}, "perf.min_effect"),
        ({"perf": None}, "perf"),
        ({"name": "Strict Rules"}, "name"),
    ],
    ids=["unsupported-dataset", "no-drop", "effect", "no-perf", "name"],
)
async def test_a_bad_create_names_the_field(
    api: httpx2.AsyncClient, changes: dict[str, Any], field: str
) -> None:
    response = await api.post("/v1/evaluators", json={**STRICT, **changes})

    body = problem(response, 422, "validation-failed")
    assert field in [error["field"] for error in body["errors"]]


async def test_the_list_pages_by_name(api: httpx2.AsyncClient) -> None:
    for name in ("b-rules", "a-rules", "c-rules"):
        await made(api, name=name)

    first = (await api.get("/v1/evaluators", params={"limit": 2})).json()
    rest = (
        await api.get("/v1/evaluators", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()

    names = [item["name"] for item in first["items"] + rest["items"]]
    assert names == ["a-rules", "b-rules", "c-rules", "default"]
    assert rest["next_cursor"] is None


async def test_a_cursor_this_api_did_not_issue_is_refused(api: httpx2.AsyncClient) -> None:
    response = await api.get("/v1/evaluators", params={"cursor": "%%%"})

    body = problem(response, 422, "validation-failed")
    assert body["errors"][0]["field"] == "cursor"


async def test_an_unknown_evaluator_is_not_found(api: httpx2.AsyncClient) -> None:
    problem(await api.get("/v1/evaluators/strict"), 404, "not-found")
    problem(await api.delete("/v1/evaluators/strict"), 404, "not-found")


async def test_an_unused_evaluator_can_be_deleted(api: httpx2.AsyncClient) -> None:
    await made(api)

    response = await api.delete("/v1/evaluators/strict")

    assert response.status_code == 204
    problem(await api.get("/v1/evaluators/strict"), 404, "not-found")


@pytest.mark.parametrize("state", ["draft", "stopped"])
async def test_an_evaluator_a_campaign_names_cant_be_deleted(
    api: httpx2.AsyncClient, service: MemoryCampaignService, state: str
) -> None:
    await made(api)
    campaign = (
        await api.post("/v1/campaigns", json={**definition(), "evaluator": "strict"})
    ).json()
    if state == "stopped":
        await api.post(f"/v1/campaigns/{campaign['id']}/start")
        await api.post(f"/v1/campaigns/{campaign['id']}/stop")
        await service.advance(campaign["id"], "stopped")

    response = await api.delete("/v1/evaluators/strict")

    assert campaign["id"] in problem(response, 409, "in-use")["detail"]
    assert (await api.get("/v1/evaluators/strict")).status_code == 200


async def test_the_built_in_evaluator_cant_be_deleted(api: httpx2.AsyncClient) -> None:
    problem(await api.delete("/v1/evaluators/default"), 409, "in-use")


@pytest.mark.parametrize("call", ["create", "delete"])
async def test_a_pod_cant_change_the_evaluators(api: httpx2.AsyncClient, call: str) -> None:
    await made(api)

    if call == "create":
        response = await api.post(
            "/v1/evaluators", json={**STRICT, "name": "lax"}, headers=as_("pod")
        )
    else:
        response = await api.delete("/v1/evaluators/strict", headers=as_("pod"))

    problem(response, 403, "forbidden")
    assert (await api.get("/v1/evaluators/strict", headers=as_("pod"))).status_code == 200


async def test_a_client_needs_the_evaluator_scopes(api: httpx2.AsyncClient) -> None:
    denied = await api.get("/v1/evaluators", headers=as_("reader-client"))
    created = await api.post("/v1/evaluators", json=STRICT, headers=as_("evaluator-client"))

    problem(denied, 403, "forbidden")
    assert created.status_code == 201


async def test_an_anonymous_caller_is_refused(api: httpx2.AsyncClient) -> None:
    problem(await api.get("/v1/evaluators", headers=as_("nobody")), 401, "unauthenticated")


async def test_a_campaign_names_an_evaluator_that_exists(api: httpx2.AsyncClient) -> None:
    unknown = await api.post("/v1/campaigns", json={**definition(), "evaluator": "strict"})
    await made(api)
    known = await api.post("/v1/campaigns", json={**definition(), "evaluator": "strict"})

    assert "evaluator" in [
        error["field"] for error in problem(unknown, 422, "validation-failed")["errors"]
    ]
    assert known.json()["evaluator"] == "strict"


async def test_a_draft_moves_only_to_an_evaluator_that_exists(api: httpx2.AsyncClient) -> None:
    campaign = (await api.post("/v1/campaigns", json=definition())).json()
    url = f"/v1/campaigns/{campaign['id']}"

    unknown = await api.patch(url, json={"evaluator": "strict"}, headers={"If-Match": '"1"'})
    await made(api)
    known = await api.patch(url, json={"evaluator": "strict"}, headers={"If-Match": '"1"'})

    problem(unknown, 422, "validation-failed")
    assert known.json()["evaluator"] == "strict"
    assert known.json()["fingerprint"] != campaign["fingerprint"]
