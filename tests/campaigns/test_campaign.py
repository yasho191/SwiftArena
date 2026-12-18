import re
import subprocess
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from records import CAMPAIGN_FILE, ENGINE_IMAGE, EXP_1, KERNELS, NOW, REGISTRY, flag_change, pushed

from swiftarena.campaigns import (
    Budget,
    Campaign,
    CampaignState,
    LatencyGoal,
    load_campaign,
    new_campaign_id,
    revise_campaign,
)
from swiftarena.errors import CampaignError, CampaignFrozenError
from swiftarena.experiments import Candidate, Experiment, Finished, InProgress, submit
from swiftarena.records import ExperimentId, ResearcherId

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
    assert campaign.goal == LatencyGoal(kind="latency", slos={"ttft_p99_ms": 500, "itl_p99_ms": 50})
    assert (campaign.workload.input_tokens, campaign.workload.output_tokens) == (1024, 256)
    assert campaign.hardware.usd_per_hour == Decimal("6.88")
    assert campaign.engine.kind == "vllm"
    assert [researcher.agent for researcher in campaign.researchers] == ["claude-code", "codex"]
    assert campaign.researcher_ids() == ["researcher-1", "researcher-2"]
    assert campaign.researchers[1].usd == Decimal("100.00")
    assert campaign.plugin == "swiftarena"
    assert campaign.budget.device_hours == 40
    assert campaign.evaluator == "default"


def test_a_file_without_an_id_gets_a_fresh_one(campaign: Campaign) -> None:
    again = load_campaign(CAMPAIGN_FILE)

    assert re.fullmatch(r"cmp-[0-9a-hjkmnp-tv-z]{26}", campaign.id)
    assert again.id != campaign.id
    assert again.fingerprint() == campaign.fingerprint()


def test_a_file_without_an_evaluator_is_judged_by_the_default(tmp_path: Path) -> None:
    document = yaml.safe_load(CAMPAIGN_FILE.read_text(encoding="utf-8"))
    del document["evaluator"]
    path = tmp_path / "campaign.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    assert load_campaign(path).evaluator == "default"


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
        ({"goal__min_effect": 0.05}, "goal.latency.min_effect"),
        ({"goal__slos": {}}, "goal.latency.slos"),
        ({"goal__slos": {"throughput": 1}}, "goal.latency.slos.throughput"),
        (
            {"goal": {"kind": "throughput", "slos": {"ttft_p99_ms": 500}}},
            "goal.throughput.slos",
        ),
        ({"model__revision": "main"}, "model.revision"),
        ({"workload__input_tokens": 0}, "workload.input_tokens"),
        ({"workload__request_rate": 4}, "workload.request_rate"),
        ({"hardware__usd_per_hour": "-1"}, "hardware.usd_per_hour"),
        ({"hardware__accelerators": 0}, "hardware.accelerators"),
        ({"hardware__instance": "m5.large"}, "hardware.instance"),
        ({"hardware__kind": "nvidia"}, "hardware.kind"),
        ({"hardware__accelerator": "Trainium2"}, "doesn't carry Trainium2"),
        ({"engine__image": "vllm/vllm-openai:latest"}, "engine.image"),
        ({"engine__flags": {"max-model-len": 4096}}, "engine.flags"),
        ({"target": {}}, "target"),
        ({"researchers__0__agent": "openhands"}, "researchers.0.agent"),
        ({"researchers__1__usd": "-1"}, "researchers.1.usd"),
        ({"researchers": []}, "researchers: List should have at least 1 item"),
        ({"budget__device_hours": -5}, "budget.device_hours"),
        ({"budget__tokens": 1000}, "budget.tokens"),
        ({"team": "Team A"}, "team"),
        ({"evaluator": "Llama Chat"}, "evaluator: String should match pattern"),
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
    goal = campaign.goal.model_copy(update={"slos": {"ttft_p99_ms": 400}})

    assert revise_campaign(campaign, "draft", goal=goal).fingerprint() != campaign.fingerprint()


def test_changing_the_budget_or_name_keeps_the_fingerprint(campaign: Campaign) -> None:
    revised = revise_campaign(
        campaign,
        "draft",
        name="renamed",
        budget=Budget(device_hours=80),
    )

    assert revised.fingerprint() == campaign.fingerprint()


def test_changing_the_team_keeps_the_fingerprint(campaign: Campaign) -> None:
    assert revise_campaign(campaign, "draft", team="research").fingerprint() == (
        campaign.fingerprint()
    )


@pytest.mark.parametrize("state", STARTED)
def test_the_goal_is_frozen_once_the_campaign_starts(campaign: Campaign, state: str) -> None:
    goal = campaign.goal.model_copy(update={"slos": {"ttft_p99_ms": 400}})

    with pytest.raises(CampaignError, match="goal: frozen"):
        revise_campaign(campaign, state, goal=goal)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field", ["workload", "hardware", "engine", "researchers", "plugin", "evaluator", "model"]
)
def test_what_the_campaign_registered_is_frozen_once_it_starts(
    campaign: Campaign, field: str
) -> None:
    changed: dict[str, Any] = {
        "workload": campaign.workload.model_copy(update={"requests_per_point": 2000}),
        "hardware": campaign.hardware.model_copy(update={"accelerators": 2}),
        "engine": campaign.engine.model_copy(
            update={"image": "vllm/vllm-openai@sha256:" + "e" * 64}
        ),
        "researchers": [
            campaign.researchers[0].model_copy(update={"instructions": "other"}),
            *campaign.researchers[1:],
        ],
        "plugin": "none",
        "evaluator": "strict",
        "model": campaign.model.model_copy(update={"revision": "f" * 40}),
    }

    with pytest.raises(CampaignFrozenError, match=f"{field}: frozen") as raised:
        revise_campaign(campaign, "running", **{field: changed[field]})

    assert raised.value.fields == [field]


def test_a_started_campaign_may_change_its_budget(campaign: Campaign) -> None:
    budget = Budget(device_hours=80)

    assert revise_campaign(campaign, "running", budget=budget).budget == budget


def test_a_campaign_keeps_its_id(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match="id"):
        revise_campaign(campaign, "draft", id=new_campaign_id())


def test_a_revision_is_validated(campaign: Campaign) -> None:
    budget = {"device_hours": -1}

    with pytest.raises(CampaignError, match=r"budget\.device_hours"):
        revise_campaign(campaign, "draft", budget=budget)


def submitted(
    campaign: Campaign, number: int, earlier: list[Experiment], **flags: int
) -> Experiment:
    return submit_candidate(campaign, flag_change(**flags), number, earlier)


def submit_candidate(
    campaign: Campaign, candidate: Candidate, number: int = 1, earlier: Sequence[Experiment] = ()
) -> Experiment:
    return submit(
        campaign,
        ExperimentId(f"EXP-{number}"),
        candidate,
        reasoning="try it",
        registry=REGISTRY,
        earlier=earlier,
        submitted_at=NOW,
        researcher=KERNELS,
    )


def test_a_pushed_image_is_submitted_with_the_patches_that_build_it(campaign: Campaign) -> None:
    candidate = pushed(campaign.id)

    experiment = submit_candidate(campaign, candidate)

    assert experiment.candidate.image.startswith(f"{REGISTRY}/swiftarena/{campaign.id}@sha256:")
    assert experiment.reasoning == "try it"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"image": ENGINE_IMAGE, "patches": []}, "the engine's image, unchanged, is the baseline"),
        ({"image": ENGINE_IMAGE, "flags": {"a": 1}}, "runs the image they build"),
        ({"patches": []}, "a pushed image needs the patches"),
        (
            {"image": f"{REGISTRY}/swiftarena/cmp-01jf0000000000000000000000@sha256:" + "9" * 64},
            "neither the engine's image nor one in",
        ),
        ({"image": "docker.io/someone/vllm@sha256:" + "9" * 64}, "neither the engine's image"),
        (
            {"image": f"{REGISTRY}/swiftarena/CAMPAIGN-evil@sha256:" + "9" * 64},
            "neither the engine's image",
        ),
    ],
    ids=[
        "unchanged",
        "patches-on-the-engine",
        "no-patches",
        "another-campaign",
        "elsewhere",
        "prefix",
    ],
)
def test_a_candidate_image_is_the_engines_or_the_campaigns_own(
    campaign: Campaign, change: dict[str, object], error: str
) -> None:
    fields = pushed(campaign.id).model_dump()
    if "CAMPAIGN" in str(change.get("image")):
        change = {**change, "image": str(change["image"]).replace("CAMPAIGN", campaign.id)}
    candidate = Candidate.model_validate({**fields, **change})

    with pytest.raises(CampaignError, match=error):
        submit_candidate(campaign, candidate)


def test_the_reasoning_is_no_part_of_the_duplicate_rule(campaign: Campaign) -> None:
    first = submit_candidate(campaign, pushed(campaign.id))
    again = submit(
        campaign,
        ExperimentId("EXP-2"),
        pushed(campaign.id),
        reasoning="the same image, argued differently",
        registry=REGISTRY,
        earlier=[first],
        submitted_at=NOW,
        researcher=KERNELS,
    )

    assert again.status == Finished(
        state="finished", outcome="duplicate", rule=None, original=first.id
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
            reasoning="why",
            registry=REGISTRY,
            earlier=[],
            submitted_at=NOW,
            researcher=KERNELS,
            parents=[ExperimentId("EXP-1")],
        )
    with pytest.raises(CampaignError, match="researcher"):
        submit(
            campaign,
            ExperimentId("EXP-2"),
            flag_change(a=1),
            reasoning="why",
            registry=REGISTRY,
            earlier=[],
            submitted_at=NOW,
            researcher=ResearcherId("researcher-3"),
        )


def test_a_researcher_submits_by_its_numbered_id(campaign: Campaign) -> None:
    experiment = submit(
        campaign,
        ExperimentId("EXP-1"),
        flag_change(a=1),
        reasoning="why",
        registry=REGISTRY,
        earlier=[],
        submitted_at=NOW,
        researcher=KERNELS,
    )

    assert experiment.researcher == "researcher-1"


def test_a_naive_submission_time_is_refused(campaign: Campaign) -> None:
    with pytest.raises(CampaignError, match="submitted_at"):
        submit(
            campaign,
            ExperimentId("EXP-1"),
            flag_change(a=1),
            reasoning="why",
            registry=REGISTRY,
            earlier=[],
            submitted_at=NOW.replace(tzinfo=None),
            researcher=KERNELS,
        )


def test_importing_the_harness_leaves_the_harness_extra_for_the_calls_that_need_it() -> None:
    imports = (
        "import sys, swiftarena.campaigns, swiftarena.experiments, swiftarena.executors; "
        "print(sorted({'fastapi', 'uvicorn', 'yaml'} & sys.modules.keys()))"
    )

    loaded = subprocess.run([sys.executable, "-c", imports], capture_output=True, text=True)

    assert loaded.stdout.strip() == "[]", loaded.stderr


@pytest.mark.parametrize("registry", ["", "registry example", "/", "UPPER.example", "a/b.example"])
def test_the_registry_is_a_host(campaign: Campaign, registry: str) -> None:
    with pytest.raises(CampaignError, match="registry"):
        submit(
            campaign,
            ExperimentId("EXP-1"),
            pushed(campaign.id),
            reasoning="why",
            registry=registry,
            earlier=[],
            submitted_at=NOW,
            researcher=KERNELS,
        )
