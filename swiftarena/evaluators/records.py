"""Evaluators, and what they measure and decide: evals, baselines, reports, the leaderboard."""

from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    Field,
    JsonValue,
    NonNegativeFloat,
    PositiveInt,
    model_validator,
)

from swiftarena.artifacts.records import ArtifactRef, require_audience
from swiftarena.records import (
    CampaignIdField,
    CommitField,
    DigestField,
    ExperimentIdField,
    HfRepoField,
    Record,
    ResearcherIdField,
    Stage,
    TargetNameField,
    TaskIdField,
    TextField,
)
from swiftarena.targets.records import Engine

# The AIPerf accuracy benchmarks an evaluator may use. Each fixes its Hugging Face dataset,
# split, prompt, and grader, so scores stay comparable with the published references.
# Left out: aime, aime24, aime25, and gpqa_diamond have 30 to 198 problems, too few to detect
# a one-point drop; lcb_codegeneration runs its dataset's loading script and the model's code.
AccuracyDataset = Literal["gsm8k", "math_500", "mmlu", "mmlu_pro", "hellaswag", "bigbench"]
EvaluatorNameField = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]

# Paired runs stop by this many ABBA blocks, for every evaluator: a cap on device time.
MAX_BLOCKS = 8


class AccuracyRule(Record):
    """The accuracy eval every candidate runs, and how far below the baseline it may score."""

    dataset: AccuracyDataset
    max_drop: Annotated[float, Field(ge=0, lt=1)] = Field(
        description="Absolute: 0.01 lets a candidate score at most 1 point below the baseline."
    )


class PerfRule(Record):
    """How much faster a candidate must be for its optimization to count."""

    min_effect: Annotated[float, Field(gt=0, lt=1)] = Field(
        description="Relative: 0.03 needs a gain of at least 3% over the baseline."
    )


class Evaluator(Record):
    """What a campaign is judged by; a campaign names one, and it never changes once made."""

    name: EvaluatorNameField
    accuracy: AccuracyRule
    perf: PerfRule


# Every campaign that leaves `evaluator` out is judged by this one.
DEFAULT_EVALUATOR = Evaluator(
    name="default",
    # GSM8K's 1,319 problems are estimated too few to resolve a one-point drop between paired
    # runs; the A/A runs of the accuracy stage measure it.
    accuracy=AccuracyRule(dataset="gsm8k", max_drop=0.02),
    perf=PerfRule(min_effect=0.03),
)


class HuggingFaceDataset(Record):
    """A Hugging Face dataset at a pinned commit; its card on the Hub records its license."""

    source: Literal["huggingface"] = "huggingface"
    repo: HfRepoField
    revision: CommitField


# Where an accuracy eval's items come from. `source` names the kind; a document without it is
# a Hugging Face dataset. A new kind is a new record with its own `source`, joined here as a
# union discriminated on `source` that still reads a missing one as "huggingface".
DatasetRef = HuggingFaceDataset


class Split(Record):
    """An accuracy eval's dev and held-out splits, fixed when the campaign starts."""

    seed_digest: DigestField
    dev: ArtifactRef
    held_out: ArtifactRef

    @model_validator(mode="after")
    def _hides_the_held_out_split(self) -> Self:
        require_audience("dev", self.dev, "campaign")
        require_audience("held_out", self.held_out, "evaluator")
        return self


class AccuracyEval(Record):
    """One accuracy eval through AIPerf, as the evaluators run it: a pinned dataset, the
    AIPerf benchmark that grades it, and the dev and held-out splits fixed at campaign start."""

    dataset: DatasetRef
    benchmark: AccuracyDataset
    split: Split | None = None


Verdict = Literal["pass", "fail", "error"]


class NoiseBar(Record):
    """The baseline's throughput against itself on one device, from A/A runs: its capacity
    within the SLOs for a latency goal, or its peak for a throughput goal."""

    device_uuid: TextField
    value: NonNegativeFloat
    blocks: PositiveInt
    measured_at: AwareDatetime


class Baseline(Record):
    """What every candidate on one target is compared with; its references are evaluator-only."""

    campaign: CampaignIdField
    target: TargetNameField
    engine: Engine
    engine_commit: CommitField
    noise: list[NoiseBar]
    profile: ArtifactRef
    references: ArtifactRef
    accuracy_noise: dict[str, NonNegativeFloat]
    fingerprint: TextField
    state: Literal["pending", "measuring", "ready", "failed"]

    @model_validator(mode="after")
    def _hides_the_references(self) -> Self:
        require_audience("profile", self.profile, "campaign")
        require_audience("references", self.references, "evaluator")
        return self


class RunEnvironment(Record):
    """Where a stage ran: node, devices, driver, clocks and temperatures, and image digests."""

    node: TextField
    device_uuids: list[str]
    driver: TextField
    clocks_mhz: dict[str, tuple[int, int]]
    temperature_c: tuple[float, float]
    images: dict[str, DigestField]


class StageReport(Record):
    """One stage's verdict on one target; researchers see `summary`, the evaluators see `detail`."""

    experiment: ExperimentIdField
    target: TargetNameField
    stage: Stage
    evaluator: Evaluator
    verdict: Verdict
    rule: str | None
    trust: Literal["inside", "outside"]
    summary: dict[str, JsonValue]
    detail: ArtifactRef
    environment: RunEnvironment | None
    inputs: TextField
    task: TaskIdField

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        require_audience("detail", self.detail, "evaluator")
        if self.verdict == "fail" and not self.rule:
            raise ValueError("rule: a failing verdict names the rule the candidate broke")
        if self.verdict == "pass" and self.rule is not None:
            raise ValueError("rule: a passing verdict breaks no rule")
        return self


class Interval(Record):
    """An estimate and its 95% interval."""

    estimate: float
    low: float
    high: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.low <= self.estimate <= self.high:
            raise ValueError("an interval needs low <= estimate <= high")
        return self


class LeaderboardEntry(Record):
    """One verified result; results rank by `usd_per_million_tokens`, lowest first.

    `gain` is the relative improvement in throughput over the baseline: capacity within the
    SLOs for a latency goal, peak throughput for a throughput goal. Generated from reports;
    nobody writes one by hand.
    """

    campaign: CampaignIdField
    experiment: ExperimentIdField
    researcher: ResearcherIdField | None
    gain: Interval
    output_tokens_per_s: Interval
    usd_per_million_tokens: Interval
    accuracy: dict[str, Interval]
    confirmed_on: Literal["second device", "same device"]
    rank: PositiveInt
