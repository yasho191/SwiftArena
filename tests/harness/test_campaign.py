import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from records import CAMPAIGN_FILE, EXP_1, NOW, TARGET, flag_change

from swiftarena.errors import CampaignError
from swiftarena.harness import (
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

SHORT_CHAT = {"input_tokens": 64, "output_tokens": 64, "request_rate": 1, "seed": 0}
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
    assert campaign.workloads[0].trace_format == "mooncake_trace"
    assert campaign.target_names() == ["h100-vllm"]
    assert sorted(campaign.researchers) == ["configs", "kernels"]
    assert campaign.budget.device_hours == {"h100-vllm": 40}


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
        ({"goal__workload": "agentic"}, "goal.workload"),
        ({"model__revision": "main"}, "model.revision"),
        ({"workloads__0__trace_format": "csv"}, "workloads.0.trace_format"),
        ({"targets__0__params__devices": 0}, "targets.0"),
        ({"budget__device_hours": {}}, "budget.device_hours"),
        ({"budget__device_hours": {"h100-vllm": 40, "h200-vllm": 1}}, "budget.device_hours"),
        ({"budget__per_researcher": {"nobody": {"device_hours": {}, "tokens": 1}}}, "nobody"),
        ({"protocol": 1}, "protocol"),
        (
            {
                "workloads__1": {
                    "name": "chat",
                    "synthetic": SHORT_CHAT,
                    "warmup_s": 0,
                    "duration_s": 1,
                }
            },
            "more than one workload is named chat",
        ),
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
        budget=Budget(device_hours={TARGET: 80}, tokens=1),
    )

    assert revised.fingerprint() == campaign.fingerprint()


def test_a_target_runtime_setting_keeps_the_fingerprint(campaign: Campaign) -> None:
    target = campaign.targets[0].model_copy(update={"runtime": {"ready_timeout": 900}})

    assert revise_campaign(campaign, "running", targets=[target]).targets == [target]


@pytest.mark.parametrize("state", STARTED)
def test_the_goal_is_frozen_once_the_campaign_starts(campaign: Campaign, state: str) -> None:
    goal = campaign.goal.model_copy(update={"min_effect": 0.05})

    with pytest.raises(CampaignError, match="goal: frozen"):
        revise_campaign(campaign, state, goal=goal)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["workloads", "targets", "protocol", "model"])
def test_what_the_campaign_registered_is_frozen_once_it_starts(
    campaign: Campaign, field: str
) -> None:
    changed: dict[str, Any] = {
        "workloads": [campaign.workloads[0].model_copy(update={"duration_s": 600})],
        "targets": [
            campaign.targets[0].model_copy(
                update={"params": {**campaign.targets[0].params, "devices": 2}}
            )
        ],
        "protocol": "2",
        "model": campaign.model.model_copy(update={"dtype": "float16"}),
    }

    with pytest.raises(CampaignError, match=f"{field}: frozen"):
        revise_campaign(campaign, "running", **{field: changed[field]})


def test_a_started_campaign_may_change_its_budget(campaign: Campaign) -> None:
    budget = Budget(device_hours={TARGET: 80}, tokens=1)

    assert revise_campaign(campaign, "running", budget=budget).budget == budget


def test_a_campaign_keeps_its_id(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match="id"):
        revise_campaign(campaign, "draft", id=new_campaign_id())


def test_a_revision_is_validated(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match=r"goal\.workload"):
        revise_campaign(
            campaign, "draft", goal=campaign.goal.model_copy(update={"workload": "nope"})
        )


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


def test_a_new_candidate_is_queued_at_static_on_every_target(campaign: Campaign) -> None:
    experiment = submitted(campaign, 1, [], **{"max-num-seqs": 128})

    assert experiment.status == {
        TARGET: InProgress(state="in_progress", stage="static", queued=True)
    }
    assert experiment.campaign == campaign.id


def test_a_repeated_candidate_is_a_duplicate_that_links_to_the_original(
    campaign: Campaign,
) -> None:
    first = submitted(campaign, 1, [], a=1, b=2)
    other = submitted(campaign, 2, [first], a=2)
    again = submitted(campaign, 3, [first, other], b=2, a=1)
    once_more = submitted(campaign, 4, [again, other, first], a=1, b=2)

    duplicate = Finished(state="finished", outcome="duplicate", rule=None, original=EXP_1)
    assert isinstance(other.status[TARGET], InProgress)
    assert again.status == {TARGET: duplicate}
    assert once_more.status == {TARGET: duplicate}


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
