import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from records import CAMPAIGN_FILE, CONFIGS, EXP_1, KERNELS, NOW, flag_change

from swiftarena.errors import CampaignError, CampaignFrozenError
from swiftarena.harness import (
    EVALUATOR_VERSION,
    Budget,
    Campaign,
    CampaignState,
    Experiment,
    ExperimentId,
    Finished,
    InProgress,
    ResearcherId,
    load_campaign,
    new_campaign_id,
    revise_campaign,
    submit,
)

STARTED: list[CampaignState] = ["baselining", "running", "stopping", "stopped", "finished"]


def write_campaign(tmp_path: Path, **overrides: Any) -> Path:
    document = yaml.safe_load(CAMPAIGN_FILE.read_text(encoding="utf-8"))
    for dotted, value in overrides.items():
        *parents, leaf = dotted.split("__")
        node = document
        for parent in parents:
            node = node[int(parent)] if isinstance(node, list) else node[parent]
        if isinstance(node, list) and int(leaf) == len(node):
            node.append(value)
        else:
            node[int(leaf) if isinstance(node, list) else leaf] = value
    path = tmp_path / "campaign.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_the_worked_example_parses_into_typed_records(campaign: Campaign) -> None:
    assert campaign.name == "llama8b-chat"
    assert campaign.goal.metric == "output_tokens_per_s"
    assert campaign.goal.accuracy[1].benchmark == "mmlu_pro"
    assert campaign.workload.trace_format == "mooncake_trace"
    assert campaign.target.engine.flags == {"max-model-len": 32768}
    assert campaign.researchers[KERNELS].agent == "claude-code"
    assert campaign.plugin == "swiftarena"
    assert campaign.budget.per_researcher[CONFIGS].usd == Decimal("100.00")
    assert campaign.evaluator == EVALUATOR_VERSION


def test_a_file_without_an_id_gets_a_fresh_one(campaign: Campaign) -> None:
    again = load_campaign(CAMPAIGN_FILE)

    assert re.fullmatch(r"cmp-[0-9A-HJKMNP-TV-Z]{26}", campaign.id)
    assert again.id != campaign.id
    assert again.fingerprint() == campaign.fingerprint()


def test_a_file_keeps_its_own_id(tmp_path: Path) -> None:
    campaign_id = new_campaign_id()

    assert load_campaign(write_campaign(tmp_path, id=campaign_id)).id == campaign_id


def test_campaign_ids_sort_by_creation_time(monkeypatch: pytest.MonkeyPatch) -> None:
    ids = []
    for millis in (1_000, 2_000, 1_000_000_000_000):
        monkeypatch.setattr("time.time_ns", lambda millis=millis: millis * 1_000_000)
        ids.append(new_campaign_id())

    assert ids == sorted(ids)
    assert len(set(ids)) == 3


@pytest.mark.parametrize(
    ("overrides", "names"),
    [
        ({"goal__min_effect": 0}, "goal.min_effect"),
        ({"goal__metric": "speed"}, "goal.metric"),
        ({"model__revision": "main"}, "model.revision"),
        ({"workload__trace_format": "csv"}, "workload.trace_format"),
        ({"target__devices": 0}, "target.devices"),
        ({"target__engine__image": "vllm/vllm-openai:latest"}, "target.engine.image"),
        ({"researchers__kernels__agent": "openhands"}, "researchers.kernels.agent"),
        ({"budget__usd": "-5"}, "budget.usd"),
        ({"budget__per_researcher": {"nobody": {"usd": "1"}}}, "nobody"),
        ({"team": "Team A"}, "team"),
        ({"surprise": True}, "surprise"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_a_bad_field_fails_with_an_error_that_names_it(
    tmp_path: Path, overrides: dict[str, Any], names: str
) -> None:
    path = write_campaign(tmp_path, **overrides)

    with pytest.raises(CampaignError, match=re.escape(names)) as raised:
        load_campaign(path)

    assert str(path) in str(raised.value)


def test_a_file_that_is_not_a_mapping_fails(tmp_path: Path) -> None:
    path = tmp_path / "campaign.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")

    with pytest.raises(CampaignError, match="mapping"):
        load_campaign(path)


def test_a_file_that_is_not_yaml_fails(tmp_path: Path) -> None:
    path = tmp_path / "campaign.yaml"
    path.write_text("name: [unclosed\n", encoding="utf-8")

    with pytest.raises(CampaignError, match="YAML"):
        load_campaign(path)


def test_changing_the_goal_changes_the_fingerprint(campaign: Campaign) -> None:
    goal = campaign.goal.model_copy(update={"min_effect": 0.05})

    assert revise_campaign(campaign, "draft", goal=goal).fingerprint() != campaign.fingerprint()


def test_changing_the_budget_or_name_keeps_the_fingerprint(campaign: Campaign) -> None:
    revised = revise_campaign(
        campaign,
        "draft",
        name="renamed",
        budget=Budget(device_hours=80, usd=Decimal("10")),
    )

    assert revised.fingerprint() == campaign.fingerprint()


def test_changing_the_team_keeps_the_fingerprint(campaign: Campaign) -> None:
    assert revise_campaign(campaign, "draft", team="research").fingerprint() == (
        campaign.fingerprint()
    )


@pytest.mark.parametrize("state", STARTED)
def test_the_goal_is_frozen_once_the_campaign_starts(campaign: Campaign, state: str) -> None:
    goal = campaign.goal.model_copy(update={"min_effect": 0.05})

    with pytest.raises(CampaignError, match="goal: frozen"):
        revise_campaign(campaign, state, goal=goal)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field", ["workload", "target", "researchers", "plugin", "evaluator", "model"]
)
def test_what_the_campaign_registered_is_frozen_once_it_starts(
    campaign: Campaign, field: str
) -> None:
    changed: dict[str, Any] = {
        "workload": campaign.workload.model_copy(update={"duration_s": 600}),
        "target": campaign.target.model_copy(update={"devices": 2}),
        "researchers": {
            **campaign.researchers,
            KERNELS: campaign.researchers[KERNELS].model_copy(update={"instructions": "other"}),
        },
        "plugin": "none",
        "evaluator": "2",
        "model": campaign.model.model_copy(update={"dtype": "float16"}),
    }

    with pytest.raises(CampaignFrozenError, match=f"{field}: frozen") as raised:
        revise_campaign(campaign, "running", **{field: changed[field]})

    assert raised.value.fields == [field]


def test_a_started_campaign_may_change_its_budget(campaign: Campaign) -> None:
    budget = Budget(device_hours=80, usd=Decimal("500"))

    assert revise_campaign(campaign, "running", budget=budget).budget == budget


def test_a_campaign_keeps_its_id(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match="id"):
        revise_campaign(campaign, "draft", id=new_campaign_id())


def test_a_revision_is_validated(campaign: Campaign) -> None:
    budget = {"device_hours": 1, "per_researcher": {"nobody": {}}}

    with pytest.raises(CampaignError, match=r"budget\.per_researcher"):
        revise_campaign(campaign, "draft", budget=budget)


def submitted(
    campaign: Campaign, number: int, earlier: list[Experiment], **flags: int
) -> Experiment:
    return submit(
        campaign,
        ExperimentId(f"EXP-{number}"),
        flag_change(**flags),
        proposal="try it",
        earlier=earlier,
        submitted_at=NOW,
    )


def test_a_new_candidate_is_queued_at_static(campaign: Campaign) -> None:
    experiment = submitted(campaign, 1, [], **{"max-num-seqs": 128})

    assert experiment.status == InProgress(state="in_progress", stage="static", queued=True)
    assert experiment.campaign == campaign.id


def test_a_repeated_candidate_is_a_duplicate_that_links_to_the_original(
    campaign: Campaign,
) -> None:
    first = submitted(campaign, 1, [], a=1, b=2)
    other = submitted(campaign, 2, [first], a=2)
    again = submitted(campaign, 3, [first, other], b=2, a=1)
    once_more = submitted(campaign, 4, [again, other, first], a=1, b=2)

    duplicate = Finished(state="finished", outcome="duplicate", rule=None, original=EXP_1)
    assert isinstance(other.status, InProgress)
    assert again.status == duplicate
    assert once_more.status == duplicate


def test_a_candidate_in_another_campaign_is_no_duplicate(campaign: Campaign) -> None:
    other_campaign = load_campaign(CAMPAIGN_FILE)
    elsewhere = submitted(other_campaign, 1, [], a=1)

    with pytest.raises(CampaignError, match="belongs to"):
        submitted(campaign, 2, [elsewhere], a=1)


def test_an_experiment_id_is_used_once(campaign: Campaign) -> None:
    first = submitted(campaign, 1, [], a=1)

    with pytest.raises(CampaignError, match="already exists"):
        submitted(campaign, 1, [first], a=2)


def test_parents_and_researcher_belong_to_the_campaign(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match="parents"):
        submit(
            campaign,
            ExperimentId("EXP-2"),
            flag_change(a=1),
            proposal="",
            earlier=[],
            submitted_at=NOW,
            parents=[ExperimentId("EXP-1")],
        )
    with pytest.raises(CampaignError, match="researcher"):
        submit(
            campaign,
            ExperimentId("EXP-2"),
            flag_change(a=1),
            proposal="",
            earlier=[],
            submitted_at=NOW,
            researcher=ResearcherId("stranger"),
        )


def test_a_naive_submission_time_is_refused(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match="submitted_at"):
        submit(
            campaign,
            ExperimentId("EXP-1"),
            flag_change(a=1),
            proposal="",
            earlier=[],
            submitted_at=NOW.replace(tzinfo=None),
        )


def test_importing_the_harness_leaves_the_harness_extra_for_the_calls_that_need_it() -> None:
    imports = (
        "import sys, swiftarena.harness; "
        "print(sorted({'fastapi', 'uvicorn', 'yaml'} & sys.modules.keys()))"
    )

    loaded = subprocess.run([sys.executable, "-c", imports], capture_output=True, text=True)

    assert loaded.stdout.strip() == "[]", loaded.stderr
