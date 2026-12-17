"""What the evaluators measure and decide: evals, baselines, reports, the leaderboard."""

from typing import Literal, Self

from pydantic import (
    AwareDatetime,
    JsonValue,
    NonNegativeFloat,
    PositiveInt,
    model_validator,
)

from swiftarena.artifacts.refs import ArtifactRef, require_audience
from swiftarena.evaluators.rules import AccuracyBenchmark, EvaluatorRules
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
    benchmark: AccuracyBenchmark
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
    rules: EvaluatorRules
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
