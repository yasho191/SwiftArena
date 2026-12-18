from datetime import UTC, datetime
from typing import Any

import pytest
from api_samples import definition
from pydantic import ValidationError

from swiftarena.api.models import (
    Campaign,
    CampaignCreate,
    CampaignUpdate,
    EvaluatorCreate,
    Page,
    Problem,
)
from swiftarena.campaigns import CampaignDefinition

NOW = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)


def test_campaign_yaml_is_the_create_body() -> None:
    created = CampaignCreate.model_validate(definition())

    assert (created.hardware.accelerator, created.engine.kind) == ("H100", "vllm")
    assert created.plugin == "swiftarena"


@pytest.mark.parametrize("field", ["id", "state", "revision", "fingerprint"])
def test_a_create_body_cant_set_the_servers_fields(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        CampaignCreate.model_validate({**definition(), field: "1"})


@pytest.mark.parametrize("name", ["Strict", "strict rules", "", "-strict"])
def test_a_campaign_names_its_evaluator_by_name(name: str) -> None:
    body = definition()
    del body["evaluator"]

    assert CampaignCreate.model_validate(body).evaluator == "default"
    with pytest.raises(ValidationError, match="evaluator"):
        CampaignCreate.model_validate({**body, "evaluator": name})
    with pytest.raises(ValidationError, match="evaluator"):
        CampaignUpdate.model_validate({"evaluator": name})


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"accuracy": {"dataset": "aime", "max_drop": 0.01}}, "accuracy.dataset"),
        ({"accuracy": {"dataset": "gsm8k", "max_drop": 1}}, "accuracy.max_drop"),
        ({"accuracy": {"dataset": "gsm8k", "max_drop": -0.01}}, "accuracy.max_drop"),
        ({"perf": {"min_effect": 0}}, "perf.min_effect"),
        ({"perf": {"min_effect": 0.03, "max_blocks": 16}}, "perf.max_blocks"),
        ({"name": "Strict"}, "name"),
    ],
)
def test_an_evaluator_body_names_each_bad_field(changes: dict[str, Any], field: str) -> None:
    body = {
        "name": "strict",
        "accuracy": {"dataset": "mmlu_pro", "max_drop": 0.005},
        "perf": {"min_effect": 0.05},
        **changes,
    }

    with pytest.raises(ValidationError, match=field.replace(".", r"\.")):
        EvaluatorCreate.model_validate(body)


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
            "id": "cmp-01jf0000000000000000000000",
            "state": "draft",
            "evaluator": "default",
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
