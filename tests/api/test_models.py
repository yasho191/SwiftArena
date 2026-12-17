from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from samples import definition

from swiftarena.api.models import Campaign, CampaignCreate, CampaignUpdate, Page, Problem
from swiftarena.campaigns import CampaignDefinition
from swiftarena.evaluators import EVALUATOR_VERSION

NOW = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)


def test_campaign_yaml_is_the_create_body() -> None:
    created = CampaignCreate.model_validate(definition())

    assert (created.hardware.accelerator, created.engine.kind) == ("H100", "vllm")
    assert created.plugin == "swiftarena"


@pytest.mark.parametrize("field", ["id", "state", "revision", "fingerprint"])
def test_a_create_body_cant_set_the_servers_fields(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        CampaignCreate.model_validate({**definition(), field: "1"})


def test_a_create_body_may_name_only_the_current_evaluator(retired_evaluator: str) -> None:
    body = definition()
    del body["evaluator"]

    assert CampaignCreate.model_validate(body).evaluator == EVALUATOR_VERSION
    with pytest.raises(ValidationError, match="judged by evaluator version '1'"):
        CampaignCreate.model_validate({**body, "evaluator": retired_evaluator})


def test_an_update_may_name_only_the_current_evaluator(retired_evaluator: str) -> None:
    assert CampaignUpdate(evaluator=EVALUATOR_VERSION).changes() == {"evaluator": "1"}
    with pytest.raises(ValidationError, match="judged by evaluator version '1'"):
        CampaignUpdate(evaluator=retired_evaluator)


def test_a_create_body_names_each_bad_field() -> None:
    body = {**definition(), "researchers": [{"agent": "claude-code", "model": "m"}]}

    with pytest.raises(ValidationError, match=r"researchers\.0\.instructions"):
        CampaignCreate.model_validate(body)


def test_an_update_covers_every_field_of_a_definition_but_the_team() -> None:
    assert set(CampaignUpdate.model_fields) == set(CampaignDefinition.model_fields) - {"team"}


def test_an_update_keeps_the_definitions_constraints() -> None:
    with pytest.raises(ValidationError, match="pattern"):
        CampaignUpdate.model_validate({"name": "not a name!"})


@pytest.mark.parametrize("body", [{"team": "other"}, {"surprise": 1}], ids=["team", "unknown"])
def test_an_update_refuses_fields_it_cant_change(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        CampaignUpdate.model_validate(body)


def test_an_update_refuses_an_explicit_null() -> None:
    with pytest.raises(ValidationError, match="plugin: send a value"):
        CampaignUpdate.model_validate({"name": "renamed", "plugin": None})


def test_an_update_changes_only_the_fields_it_sends() -> None:
    update = CampaignUpdate.model_validate({"name": "renamed", "budget": definition()["budget"]})

    assert sorted(update.changes()) == ["budget", "name"]


def test_the_resource_round_trips_through_json() -> None:
    campaign = Campaign.model_validate(
        {
            **definition(),
            "id": "cmp-01JF0000000000000000000000",
            "state": "draft",
            "evaluator": "1",
            "fingerprint": "ab" * 32,
            "revision": 1,
            "created_at": NOW,
            "updated_at": NOW,
            "started_at": None,
        }
    )

    assert Campaign.model_validate_json(campaign.model_dump_json()) == campaign


def test_a_page_and_a_problem_carry_their_shapes() -> None:
    page = Page[int](items=[1, 2], next_cursor=None)
    problem = Problem(type="https://swiftarena.dev/problems/x", title="X", status=409)

    assert page.model_dump() == {"items": [1, 2], "next_cursor": None}
    assert problem.errors == []
