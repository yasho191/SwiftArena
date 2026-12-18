import pytest
from records import TARGET, TASK

from swiftarena.artifacts import ReportKey
from swiftarena.records import CampaignId, ExperimentId

CAMPAIGN = CampaignId("cmp-01jf0000000000000000000000")
KEY = ReportKey(
    campaign=CAMPAIGN,
    experiment=ExperimentId("EXP-3"),
    target=TARGET,
    stage="e2e",
    task=TASK,
    epoch=2,
)


def test_the_report_key_follows_the_bucket_layout() -> None:
    assert KEY.report() == f"campaigns/{CAMPAIGN}/results/EXP-3/h100-vllm/e2e/{TASK}/2/report.json"
    assert (
        KEY.evidence("samples.jsonl")
        == f"evaluators/{CAMPAIGN}/evidence/EXP-3/h100-vllm/e2e/{TASK}/2/samples.jsonl"
    )


def test_report_and_evidence_keys_parse_back_to_their_attempt() -> None:
    assert ReportKey.parse(KEY.report()) == KEY
    assert ReportKey.parse(KEY.evidence("profile.json")) == KEY


def test_tasks_of_no_experiment_use_the_campaign_segment() -> None:
    key = KEY.model_copy(update={"experiment": "campaign", "stage": "baseline"})

    assert ReportKey.parse(key.report()) == key


@pytest.mark.parametrize(
    "key",
    [
        KEY.report().replace("report.json", "other.json"),
        KEY.report().replace("/2/", "/02/"),
        KEY.report().replace("EXP-3", "EXP-03"),
        KEY.report().replace("e2e", "lunch"),
        KEY.report().replace("campaigns/", "evaluators/"),
        KEY.evidence("x").replace("evaluators/", "campaigns/"),
        KEY.evidence("x").replace("/x", "/../x"),
        KEY.report() + "/extra",
    ],
    ids=[
        "name",
        "epoch",
        "experiment",
        "stage",
        "report-as-evidence",
        "evidence-in-tree",
        "dotdot",
        "extra",
    ],
)
def test_any_other_layout_is_refused(key: str) -> None:
    with pytest.raises(ValueError, match="report or evidence key"):
        ReportKey.parse(key)


@pytest.mark.parametrize("name", ["", "../up", "a/b", ".hidden"])
def test_an_evidence_name_is_one_safe_file_name(name: str) -> None:
    with pytest.raises(ValueError, match="evidence name"):
        KEY.evidence(name)
