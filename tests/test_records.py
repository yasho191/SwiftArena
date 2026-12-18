from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError
from records import (
    COMMIT,
    CONFIGS,
    EXP_1,
    EXP_3,
    KERNELS,
    NOW,
    SESSION,
    TARGET,
    TASK,
    artifact,
    digest,
    flag_change,
    patch,
)

from swiftarena.campaigns import Campaign, Finding, Goal, LatencyGoal, ThroughputGoal, Workload
from swiftarena.evaluators import (
    DEFAULT_EVALUATOR,
    MAX_BLOCKS,
    AccuracyEval,
    Baseline,
    DatasetRef,
    Interval,
    LeaderboardEntry,
    NoiseBar,
    RunEnvironment,
    Split,
    StageReport,
)
from swiftarena.experiments import (
    Candidate,
    Experiment,
    Finished,
    InProgress,
    PatchFile,
    candidate_fingerprint,
)
from swiftarena.researchers import PluginLoad, PluginRef, Session
from swiftarena.targets import Engine, Hardware

GOAL: TypeAdapter[Goal] = TypeAdapter(Goal)
IMAGE = "vllm/vllm-openai:v0.35.0@sha256:" + "ab" * 32
ENGINE = Engine(kind="vllm", image=IMAGE)
GSM8K = DatasetRef(repo="openai/gsm8k", revision=COMMIT)
KERNEL = Candidate(
    image="registry.example/swiftarena/cmp@sha256:" + "9" * 64,
    flags={"max-num-seqs": 128},
    patches=[patch("0001-fuse-silu-and-mul.patch"), patch("0002-tune-blocks.patch", "d")],
    ops=["SiluAndMul"],
)


def experiment(campaign: Campaign) -> Experiment:
    candidate = flag_change(**{"max-num-seqs": 128})
    return Experiment(
        id=EXP_3,
        campaign=campaign.id,
        researcher=KERNELS,
        session=None,
        parents=[EXP_1],
        reasoning="Halving max-num-seqs frees KV cache for longer batches at the SLO.",
        candidate=candidate,
        fingerprint=candidate_fingerprint(candidate),
        status=InProgress(state="in_progress", stage="e2e", queued=False),
        submitted_at=NOW,
    )


def records(campaign: Campaign) -> list[BaseModel]:
    split = Split(
        seed_digest=digest("c"), dev=artifact("d"), held_out=artifact("e", audience="evaluator")
    )
    plugin = PluginRef(name="triton-tuning", digest=digest("f"))
    return [
        campaign,
        AccuracyEval(dataset=GSM8K, benchmark="gsm8k", split=split),
        Workload(
            input_tokens=128,
            output_tokens=256,
            requests_per_point=500,
        ),
        Baseline(
            campaign=campaign.id,
            target=TARGET,
            engine=ENGINE,
            engine_commit=COMMIT,
            noise=[
                NoiseBar(
                    device_uuid="GPU-1",
                    value=0.007,
                    blocks=8,
                    measured_at=NOW,
                )
            ],
            profile=artifact("1"),
            references=artifact("2", audience="evaluator"),
            accuracy_noise={"gsm8k": 0.0},
            fingerprint="baseline",
            state="ready",
        ),
        Session(
            id=SESSION,
            campaign=campaign.id,
            researcher=KERNELS,
            target=TARGET,
            task=TASK,
            input_tokens=1200,
            output_tokens=300,
            device_seconds=42.5,
            transcript=artifact("3"),
            plugins=[PluginLoad(plugin=plugin, loaded=["skills/autotune"], skipped=[])],
            ended_because="budget",
        ),
        KERNEL,
        patch(),
        experiment(campaign),
        StageReport(
            experiment=EXP_3,
            target=TARGET,
            stage="integration",
            evaluator=DEFAULT_EVALUATOR,
            verdict="fail",
            rule="integration.fidelity",
            trust="outside",
            summary={"failed_shapes": 2},
            detail=artifact("5", audience="evaluator"),
            environment=RunEnvironment(
                node="ip-10-0-0-1",
                device_uuids=["GPU-1"],
                driver="580.65",
                clocks_mhz={"graphics": (1980, 1980)},
                temperature_c=(41.0, 63.5),
                images={"experiment/experiment": digest("6")},
            ),
            inputs="inputs",
            task=TASK,
        ),
        LeaderboardEntry(
            campaign=campaign.id,
            experiment=EXP_3,
            researcher=CONFIGS,
            gain=Interval(estimate=0.05, low=0.03, high=0.07),
            output_tokens_per_s=Interval(estimate=3226, low=3175, high=3277),
            usd_per_million_tokens=Interval(estimate=0.59, low=0.58, high=0.60),
            accuracy={"gsm8k": Interval(estimate=0.0, low=0.0, high=0.0)},
            confirmed_on="same device",
            rank=1,
        ),
        Finding(
            id="F-1",
            campaign=campaign.id,
            author="evaluators",
            title="SiluAndMul is 3% of step time",
            body="The baseline profile.",
            cites=[EXP_3],
            created_at=NOW,
        ),
    ]


def test_every_record_round_trips_through_json(campaign: Campaign) -> None:
    for record in records(campaign):
        assert type(record).model_validate_json(record.model_dump_json()) == record


def test_records_are_frozen(campaign: Campaign) -> None:
    with pytest.raises(ValidationError, match="frozen"):
        campaign.name = "renamed"


def test_an_unknown_field_is_refused_by_name(campaign: Campaign) -> None:
    with pytest.raises(ValidationError, match="budgett"):
        Campaign.model_validate({**campaign.model_dump(), "budgett": {}})


@pytest.mark.parametrize(
    "names",
    [
        ["0002-b.patch", "0001-a.patch"],
        ["0001-a.patch", "0001-a.patch"],
    ],
    ids=["out-of-order", "twice"],
)
def test_a_patch_series_is_listed_once_in_order(names: list[str]) -> None:
    with pytest.raises(ValidationError, match="in the order it applies"):
        Candidate.model_validate(
            {**KERNEL.model_dump(), "patches": [patch(name).model_dump() for name in names]}
        )


@pytest.mark.parametrize(
    "name", ["fuse.patch", "0001-../x.patch", "0001-a/b.patch", "0001-A.patch", "0001-a.diff"]
)
def test_a_patch_is_named_as_a_numbered_series_names_it(name: str) -> None:
    with pytest.raises(ValidationError, match="name"):
        PatchFile(name=name, digest=digest("e"), size=1)


def test_an_experiments_files_live_in_its_campaigns_shared_tree(campaign: Campaign) -> None:
    pushed = experiment(campaign).model_copy(update={"candidate": KERNEL})
    prefix = f"campaigns/{campaign.id}/experiments/EXP-3/"

    assert pushed.reasoning_key() == prefix + "reasoning.md"
    assert pushed.patch_keys() == [
        prefix + "patches/0001-fuse-silu-and-mul.patch",
        prefix + "patches/0002-tune-blocks.patch",
    ]


def test_ops_are_a_set_so_their_order_keeps_the_fingerprint() -> None:
    two = Candidate.model_validate({**KERNEL.model_dump(), "ops": ["A", "B", "A"]})
    three = Candidate.model_validate({**KERNEL.model_dump(), "ops": ["B", "A"]})

    assert three.ops == ["A", "B"]
    assert candidate_fingerprint(two) == candidate_fingerprint(three)


def test_the_candidate_fingerprint_follows_the_image_and_every_patch_digest() -> None:
    other_image = KERNEL.model_copy(update={"image": KERNEL.image[:-1] + "8"})
    other_patch = KERNEL.model_copy(
        update={"patches": [patch("0001-fuse-silu-and-mul.patch", "c")]}
    )

    assert candidate_fingerprint(KERNEL) == candidate_fingerprint(KERNEL.model_copy())
    assert candidate_fingerprint(other_image) != candidate_fingerprint(KERNEL)
    assert candidate_fingerprint(other_patch) != candidate_fingerprint(KERNEL)


def test_the_candidate_fingerprint_ignores_key_order() -> None:
    assert candidate_fingerprint(flag_change(a=1, b=2)) == candidate_fingerprint(
        flag_change(b=2, a=1)
    )


def test_an_experiment_must_carry_its_candidates_fingerprint(campaign: Campaign) -> None:
    fields = experiment(campaign).model_dump()

    with pytest.raises(ValidationError, match="fingerprint"):
        Experiment.model_validate({**fields, "fingerprint": "0" * 64})


def test_a_duplicate_names_its_original_and_nothing_else_does() -> None:
    with pytest.raises(ValidationError, match="original"):
        Finished(state="finished", outcome="duplicate", rule=None)
    with pytest.raises(ValidationError, match="original"):
        Finished(state="finished", outcome="rejected", rule="static.x", original=EXP_1)


def baseline_fields(campaign: Campaign) -> dict[str, Any]:
    baseline = next(r for r in records(campaign) if isinstance(r, Baseline))
    return baseline.model_dump()


@pytest.mark.parametrize(
    ("field", "audience"), [("references", "campaign"), ("profile", "evaluator")]
)
def test_baseline_artifacts_keep_their_audience(
    campaign: Campaign, field: str, audience: str
) -> None:
    fields = baseline_fields(campaign)
    fields[field] = {**fields[field], "audience": audience}

    with pytest.raises(ValidationError, match=field):
        Baseline.model_validate(fields)


def test_the_held_out_split_is_evaluator_only() -> None:
    with pytest.raises(ValidationError, match="held_out"):
        Split(seed_digest=digest("c"), dev=artifact("d"), held_out=artifact("e"))


def test_a_stage_reports_detail_is_evaluator_only(campaign: Campaign) -> None:
    report = next(r for r in records(campaign) if isinstance(r, StageReport))

    with pytest.raises(ValidationError, match="detail"):
        report.model_validate({**report.model_dump(), "detail": artifact("5").model_dump()})


def test_a_failing_report_names_its_rule(campaign: Campaign) -> None:
    report = next(r for r in records(campaign) if isinstance(r, StageReport))

    with pytest.raises(ValidationError, match="rule"):
        report.model_validate({**report.model_dump(), "rule": None})


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens"])
def test_a_workloads_lengths_are_positive(field: str) -> None:
    fields: dict[str, Any] = {
        "input_tokens": 1,
        "output_tokens": 1,
    }
    with pytest.raises(ValidationError, match=field):
        Workload.model_validate({**fields, field: 0})


@pytest.mark.parametrize("field", ["request_rate", "concurrency", "dataset", "duration_s", "name"])
def test_a_workload_is_only_the_shape_of_its_requests(field: str) -> None:
    fields: dict[str, Any] = {
        "input_tokens": 1,
        "output_tokens": 1,
    }
    with pytest.raises(ValidationError, match=field):
        Workload.model_validate({**fields, field: 1})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo", "gsm8k"),
        ("repo", "../etc/x"),
        ("revision", "main"),
        ("source", "upload"),
        ("license", "MIT"),
    ],
    ids=["no-owner", "path", "branch", "unknown-source", "license"],
)
def test_a_dataset_is_a_hugging_face_repo_at_a_commit(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match=field):
        DatasetRef.model_validate({**GSM8K.model_dump(), field: value})


def test_a_dataset_without_a_source_is_a_hugging_face_dataset() -> None:
    fields = GSM8K.model_dump()
    del fields["source"]

    assert DatasetRef.model_validate(fields) == GSM8K
    assert GSM8K.source == "huggingface"


def test_a_model_sets_no_serving_dtype(campaign: Campaign) -> None:
    with pytest.raises(ValidationError, match="dtype"):
        campaign.model.model_validate({**campaign.model.model_dump(), "dtype": "bfloat16"})


def test_a_model_repo_names_its_owner(campaign: Campaign) -> None:
    with pytest.raises(ValidationError, match="repo"):
        campaign.model.model_validate({**campaign.model.model_dump(), "repo": "llama"})


@pytest.mark.parametrize(
    "slo",
    [
        {"kind": "latency", "slos": {}},
        {"kind": "latency", "slos": {"tokens_per_s": 10}},
        {"kind": "throughput", "request_rate": 8},
        {"kind": "throughput", "minimize": "ttft_p99_ms"},
        {"kind": "throughput", "slos": {"ttft_p99_ms": 500}},
        {"kind": "both"},
        {"slos": {"ttft_p99_ms": 500}},
    ],
    ids=["no-slo", "not-latency", "rate", "minimize", "slos", "unknown-kind", "no-kind"],
)
def test_a_goal_is_scoped_to_latency_or_throughput(slo: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match=r"kind|slos|request_rate|minimize|Extra inputs"):
        GOAL.validate_python(slo)


@pytest.mark.parametrize(
    "levels", [[4], [8, 4], [4, 4, 8], [0, 4]], ids=["one", "falling", "repeated", "zero"]
)
def test_a_sweep_has_rising_concurrency_levels(levels: list[int]) -> None:
    with pytest.raises(ValidationError, match="concurrencies"):
        LatencyGoal(kind="latency", slos={"ttft_p99_ms": 500}, concurrencies=levels)
    with pytest.raises(ValidationError, match="concurrencies"):
        ThroughputGoal(kind="throughput", concurrencies=levels)


def test_a_sweep_defaults_to_doubling_levels() -> None:
    slo = LatencyGoal(kind="latency", slos={"ttft_p99_ms": 500})

    assert slo.concurrencies == [1, 2, 4, 8, 16, 32, 64, 128, 256]


def test_a_load_point_has_enough_requests_for_a_p99() -> None:
    with pytest.raises(ValidationError, match="requests_per_point"):
        Workload(input_tokens=1, output_tokens=1, requests_per_point=99)


def test_a_throughput_goal_names_nothing_but_its_kind() -> None:
    goal = GOAL.validate_python({"kind": "throughput"})

    assert goal == ThroughputGoal(kind="throughput")
    assert goal.concurrencies == [1, 2, 4, 8, 16, 32, 64, 128, 256]


def test_the_default_evaluator_judges_gsm8k_within_two_points_and_gains_of_3_percent() -> None:
    accuracy, perf = DEFAULT_EVALUATOR.accuracy, DEFAULT_EVALUATOR.perf

    assert DEFAULT_EVALUATOR.name == "default"
    assert (accuracy.dataset, accuracy.max_drop, perf.min_effect) == ("gsm8k", 0.02, 0.03)
    assert MAX_BLOCKS == 8


def test_a_campaign_sets_no_evaluation_rules(campaign: Campaign) -> None:
    for field in ("min_effect", "accuracy", "max_blocks"):
        with pytest.raises(ValidationError, match=field):
            GOAL.validate_python({**campaign.goal.model_dump(), field: 1})


@pytest.mark.parametrize(
    ("accelerator", "instance", "kind"),
    [
        ("H100", "p5.48xlarge", "nvidia"),
        ("A100", "p4d.24xlarge", "nvidia"),
        ("L40S", "g6e.xlarge", "nvidia"),
        ("Trainium2", "trn2.48xlarge", "neuron"),
        ("Inferentia2", "inf2.xlarge", "neuron"),
    ],
)
def test_the_accelerator_names_its_maker(accelerator: str, instance: str, kind: str) -> None:
    hardware = Hardware.model_validate(
        {"accelerator": accelerator, "instance": instance, "usd_per_hour": "1"}
    )

    assert (hardware.kind, hardware.label) == (kind, accelerator.lower())


@pytest.mark.parametrize("instance", ["m5.large", "c7i.4xlarge", "p5", "NVIDIA-H100-80GB-HBM3"])
def test_the_instance_is_an_accelerated_ec2_type(instance: str) -> None:
    with pytest.raises(ValidationError, match="not an EC2 GPU or Trainium instance type"):
        Hardware(accelerator="H100", instance=instance, usd_per_hour=Decimal("1"))


@pytest.mark.parametrize(
    ("accelerator", "instance"), [("H100", "trn2.48xlarge"), ("Trainium2", "p5.48xlarge")]
)
def test_the_instance_carries_the_accelerators_maker(accelerator: str, instance: str) -> None:
    with pytest.raises(ValidationError, match="doesn't carry"):
        Hardware.model_validate(
            {"accelerator": accelerator, "instance": instance, "usd_per_hour": "1"}
        )


def test_an_unknown_accelerator_is_refused() -> None:
    with pytest.raises(ValidationError, match="accelerator"):
        Hardware.model_validate(
            {"accelerator": "TPUv5", "instance": "p5.48xlarge", "usd_per_hour": "1"}
        )


def test_a_target_has_a_positive_price() -> None:
    with pytest.raises(ValidationError, match="usd_per_hour"):
        Hardware(accelerator="H100", instance="p5.48xlarge", usd_per_hour=Decimal("0"))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("image", "vllm/vllm-openai:v0.35.0"),
        ("image", "vllm/vllm-openai@sha256:short"),
    ],
    ids=["tag-only", "bad-digest"],
)
def test_an_engine_is_pinned(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match=field):
        Engine.model_validate({**ENGINE.model_dump(), field: value})


def test_a_model_revision_is_a_commit_not_a_branch(campaign: Campaign) -> None:
    with pytest.raises(ValidationError, match="revision"):
        campaign.model.model_validate({**campaign.model.model_dump(), "revision": "main"})


@pytest.mark.parametrize(
    "experiment_id", ["EXP-0", "exp-3", "EXP-3/../x"], ids=["zero", "lowercase", "path"]
)
def test_experiment_ids_keep_their_form(campaign: Campaign, experiment_id: str) -> None:
    fields = experiment(campaign).model_dump()

    with pytest.raises(ValidationError, match="id"):
        Experiment.model_validate({**fields, "id": experiment_id})


def test_a_naive_timestamp_is_refused(campaign: Campaign) -> None:
    fields = experiment(campaign).model_dump()

    with pytest.raises(ValidationError, match="submitted_at"):
        Experiment.model_validate({**fields, "submitted_at": NOW.replace(tzinfo=None)})


def test_an_interval_is_ordered() -> None:
    with pytest.raises(ValidationError, match="low"):
        Interval(estimate=0.01, low=0.02, high=0.03)


def test_the_engine_suits_the_hardware(campaign: Campaign) -> None:
    neuron = {
        **campaign.hardware.model_dump(),
        "accelerator": "Trainium2",
        "instance": "trn2.48xlarge",
    }

    with pytest.raises(ValidationError, match=r"engine\.kind: neuron hardware runs vllm-neuron"):
        Campaign.model_validate({**campaign.model_dump(), "hardware": neuron})


@pytest.mark.parametrize("field", ["flags", "env", "source"])
def test_a_campaign_cant_configure_the_baseline_engine(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        Engine.model_validate({**ENGINE.model_dump(), field: {"max-model-len": 4096}})


@pytest.mark.parametrize("usd", ["-1", "0.0000001"], ids=["negative", "sub-micro"])
def test_a_researchers_dollar_cap_is_a_non_negative_amount(campaign: Campaign, usd: str) -> None:
    researchers = [{**campaign.researchers[0].model_dump(), "usd": usd}]

    with pytest.raises(ValidationError, match="usd"):
        Campaign.model_validate({**campaign.model_dump(), "researchers": researchers})


def test_every_researcher_has_a_dollar_cap(campaign: Campaign) -> None:
    researcher = campaign.researchers[0].model_dump()
    del researcher["usd"]

    with pytest.raises(ValidationError, match=r"researchers\.0\.usd"):
        Campaign.model_validate({**campaign.model_dump(), "researchers": [researcher]})


def test_a_campaign_budget_has_no_dollar_total(campaign: Campaign) -> None:
    with pytest.raises(ValidationError, match=r"budget\.usd"):
        Campaign.model_validate(
            {**campaign.model_dump(), "budget": {"device_hours": 1, "usd": "10"}}
        )


def test_the_plugin_is_swiftarenas_unless_another_is_named(campaign: Campaign) -> None:
    fields = campaign.model_dump()
    del fields["plugin"]

    assert Campaign.model_validate(fields).plugin == "swiftarena"
    assert Campaign.model_validate({**fields, "plugin": "none"}).plugin == "none"
    with pytest.raises(ValidationError, match="plugin"):
        Campaign.model_validate({**fields, "plugin": "someone-elses"})
