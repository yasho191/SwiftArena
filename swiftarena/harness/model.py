"""The harness records: campaigns, baselines, sessions, candidates, experiments, and reports."""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated, Literal, NewType, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    ValidationError,
    field_validator,
    model_validator,
)

CampaignId = NewType("CampaignId", str)
ExperimentId = NewType("ExperimentId", str)
ResearcherId = NewType("ResearcherId", str)
SessionId = NewType("SessionId", str)
TaskId = NewType("TaskId", str)
TargetName = NewType("TargetName", str)
TeamId = NewType("TeamId", str)
Digest = NewType("Digest", str)

# Names that become S3 key segments or file names are kept to a safe alphabet.
_Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
_CampaignId = Annotated[CampaignId, Field(pattern=r"^cmp-[0-9A-HJKMNP-TV-Z]{26}$")]
_ExperimentId = Annotated[ExperimentId, Field(pattern=r"^EXP-[1-9][0-9]*$")]
_ResearcherId = Annotated[ResearcherId, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
_SessionId = Annotated[SessionId, Field(min_length=1)]
_TaskId = Annotated[TaskId, Field(pattern=r"^[0-9a-f]{64}$")]
_TargetName = Annotated[TargetName, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
_TeamId = Annotated[TeamId, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
_Digest = Annotated[Digest, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
_Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
_Revision = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|sha256:[0-9a-f]{64})$")]
_PinnedImage = Annotated[str, Field(pattern=r"^[^@\s]+@sha256:[0-9a-f]{64}$")]
_Text = Annotated[str, Field(min_length=1)]
_HfRepo = Annotated[str, Field(pattern=r"^[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*$")]
_Usd = Annotated[Decimal, Field(ge=0, decimal_places=6)]

# The constrained form of a campaign's name, for schemas that reuse the records' rules.
CampaignName = _Name

# The version of the evaluators that judges new campaigns; a campaign keeps its own once started.
EVALUATOR_VERSION = "1"

Audience = Literal["campaign", "evaluator"]
LatencyMetric = Literal["ttft_p50_ms", "ttft_p99_ms", "itl_p50_ms", "itl_p99_ms", "latency_p99_ms"]
CampaignState = Literal[
    "draft", "baselining", "running", "paused", "stopping", "stopped", "finished"
]
Stage = Literal[
    "static", "correctness", "micro", "integration", "e2e", "attribution", "confirm", "promotion"
]
Outcome = Literal[
    "duplicate", "rejected", "no_gain", "held", "verified", "errored", "cancelled", "promoted"
]
Verdict = Literal["pass", "fail", "error"]
TaskKind = Literal[
    "session", "static", "kernel", "integration", "e2e", "confirm", "aa", "baseline", "stage-data"
]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _repeated(names: Iterable[str]) -> str:
    return ", ".join(sorted(name for name, count in Counter(names).items() if count > 1))


def _digest(value: JsonValue) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class ArtifactRef(_Record):
    """One object in the artifact store, addressed by its content digest."""

    digest: _Digest
    size: NonNegativeInt
    media_type: _Text
    audience: Audience
    key: str | None = None


def _require_audience(field: str, ref: ArtifactRef | None, audience: Audience) -> None:
    if ref is not None and ref.audience != audience:
        raise ValueError(f"{field}: the audience must be {audience!r}, not {ref.audience!r}")


class ModelRef(_Record):
    """A Hugging Face model at a pinned commit, served in the precision its weights use."""

    repo: _HfRepo
    revision: _Commit


class HuggingFaceDataset(_Record):
    """A Hugging Face dataset at a pinned commit; its card on the Hub records its license."""

    source: Literal["huggingface"] = "huggingface"
    repo: _HfRepo
    revision: _Commit


# Where an accuracy eval's items come from. `source` names the kind; a document without it is
# a Hugging Face dataset. A new kind is a new record with its own `source`, joined here as a
# union discriminated on `source` that still reads a missing one as "huggingface".
DatasetRef = HuggingFaceDataset


class Split(_Record):
    """An accuracy eval's dev and held-out splits, fixed when the campaign starts."""

    seed_digest: _Digest
    dev: ArtifactRef
    held_out: ArtifactRef

    @model_validator(mode="after")
    def _hides_the_held_out_split(self) -> Self:
        _require_audience("dev", self.dev, "campaign")
        _require_audience("held_out", self.held_out, "evaluator")
        return self


class AccuracyEval(_Record):
    """One accuracy eval through AIPerf, as the evaluators run it: a pinned dataset, the
    AIPerf benchmark that grades it, and the dev and held-out splits fixed at campaign start."""

    dataset: DatasetRef
    benchmark: _Text
    split: Split | None = None


DEFAULT_CONCURRENCIES = (1, 2, 4, 8, 16, 32, 64, 128, 256)
_Concurrencies = Annotated[list[PositiveInt], Field(min_length=2)]


def _default_levels() -> list[int]:
    return list(DEFAULT_CONCURRENCIES)


def _rising(levels: list[int]) -> list[int]:
    if levels != sorted(set(levels)):
        raise ValueError("list each level once, lowest first")
    return levels


class LatencyGoal(_Record):
    """Online serving: keep latency within these SLOs, and serve as much traffic as possible.

    Each turn sweeps `concurrencies`, the requests kept in flight, for both sides. Capacity is
    the throughput at which the first SLO breaks, interpolated between the last level that
    meets every SLO and the first that doesn't.
    """

    kind: Literal["latency"]
    slos: dict[LatencyMetric, PositiveFloat] = Field(min_length=1)
    concurrencies: _Concurrencies = Field(default_factory=_default_levels)

    @field_validator("concurrencies")
    @classmethod
    def _levels_rise(cls, levels: list[int]) -> list[int]:
        return _rising(levels)


class ThroughputGoal(_Record):
    """Offline or batch serving: serve as many output tokens per second as possible, whatever
    the latency.

    Each turn sweeps `concurrencies` for both sides, and throughput is the highest output
    tokens per second at any level, which a single fixed concurrency could miss.
    """

    kind: Literal["throughput"]
    concurrencies: _Concurrencies = Field(default_factory=_default_levels)

    @field_validator("concurrencies")
    @classmethod
    def _levels_rise(cls, levels: list[int]) -> list[int]:
        return _rising(levels)


# Both kinds rank by cost per 1M output tokens on the campaign's hardware.
Goal = Annotated[LatencyGoal | ThroughputGoal, Field(discriminator="kind")]


class EvaluatorRules(_Record):
    """One version of the evaluators' rulebook: what every campaign under it is judged by.

    A campaign sets only its goal, the SLO. A win is at least `min_effect` better than the
    baseline, and beyond the device's noise bar. Every candidate runs every eval in `evals`,
    by AIPerf benchmark and Hugging Face dataset, and may score at most `max_accuracy_drop`
    below the baseline on each, as a non-inferiority bound. Paired runs stop by `max_blocks`.
    """

    version: _Text
    min_effect: PositiveFloat
    max_blocks: PositiveInt
    max_accuracy_drop: Annotated[float, Field(ge=0, lt=1)]
    evals: dict[_Text, _HfRepo] = Field(min_length=1)


# Every version the evaluators have had; a campaign keeps its own once it starts. The evals'
# dataset commits are pinned here when the accuracy stage is built.
RULES: Mapping[str, EvaluatorRules] = MappingProxyType(
    {
        "1": EvaluatorRules(
            version="1",
            min_effect=0.03,
            max_blocks=8,
            max_accuracy_drop=0.01,
            evals={
                "gsm8k": "openai/gsm8k",
                "mmlu_pro": "TIGER-Lab/MMLU-Pro",
                "math_500": "HuggingFaceH4/MATH-500",
            },
        )
    }
)


class Workload(_Record):
    """The shape of every request: fixed input and output lengths, from seeded prompts.

    The load is not part of it: the goal's SLO decides it. Each load point runs
    `warmup_requests`, which no measurement uses, then `requests_per_point`, so latency
    percentiles have the same precision at every load. AIPerf generates the prompts from
    `seed`, so both sides get the same ones.
    """

    name: _Name
    input_tokens: PositiveInt
    output_tokens: PositiveInt
    seed: NonNegativeInt = 0
    warmup_requests: NonNegativeInt = 100
    requests_per_point: Annotated[int, Field(ge=100)] = 1000


class Budget(_Record):
    """The campaign's device hours on its target, and its deadline.

    Model spend has no campaign total: each researcher has its own cap, in USD.
    """

    device_hours: NonNegativeFloat
    deadline: AwareDatetime | None = None


class PluginRef(_Record):
    """One pushed plugin, pinned by the digest of its tarball."""

    name: _Name
    digest: _Digest


PluginChoice = PluginRef | Literal["swiftarena", "none"]


AcceleratorType = Literal[
    "A10G", "L4", "L40S", "A100", "H100", "H200", "B200", "Trainium", "Trainium2", "Inferentia2"
]
# The accelerator types a campaign may name, by maker; a new type is one entry here.
_MAKERS: dict[str, Literal["nvidia", "neuron"]] = {
    "A10G": "nvidia",
    "L4": "nvidia",
    "L40S": "nvidia",
    "A100": "nvidia",
    "H100": "nvidia",
    "H200": "nvidia",
    "B200": "nvidia",
    "Trainium": "neuron",
    "Trainium2": "neuron",
    "Inferentia2": "neuron",
}
_FAMILIES: dict[str, Literal["nvidia", "neuron"]] = {
    "p": "nvidia",
    "g": "nvidia",
    "trn": "neuron",
    "inf": "neuron",
}
_INSTANCE = re.compile(r"(?P<family>[a-z]+)\d+[a-z0-9-]*\.[a-z0-9]+")


class Hardware(_Record):
    """What a campaign's candidates run on: an accelerator type, the EC2 instance type that
    carries it, and how many accelerators one engine uses; every candidate uses the same.

    `usd_per_hour` is what those accelerators cost: the instance's price times
    `accelerators` over the instance's total. It turns capacity into the cost per 1M output
    tokens that ranks the leaderboard.
    """

    accelerator: AcceleratorType
    instance: Annotated[str, Field(examples=["p5.48xlarge", "trn2.48xlarge"])]
    accelerators: PositiveInt = 1
    usd_per_hour: Annotated[Decimal, Field(gt=0, decimal_places=6)]

    @property
    def kind(self) -> Literal["nvidia", "neuron"]:
        """The accelerator's maker."""
        return _MAKERS[self.accelerator]

    @property
    def label(self) -> TargetName:
        """How reports and the leaderboard name this hardware: the accelerator, lowercase."""
        return TargetName(self.accelerator.lower())

    @model_validator(mode="after")
    def _instance_carries_it(self) -> Self:
        match = _INSTANCE.fullmatch(self.instance)
        if match is None or match["family"] not in _FAMILIES:
            raise ValueError(
                f"instance: {self.instance!r} is not an EC2 GPU or Trainium instance type, "
                "such as p5.48xlarge"
            )
        if _FAMILIES[match["family"]] != self.kind:
            raise ValueError(
                f"instance: a {self.instance} doesn't carry {self.accelerator} accelerators"
            )
        return self


class Engine(_Record):
    """The pinned baseline engine, run with its own defaults: no campaign sets its flags.

    `image` is pinned by digest, from any registry, such as Docker Hub or ECR. The engine's
    source commit is read from the image when the baseline is measured, and recorded with it.
    Candidates change flags; the baseline they're measured against is the engine as released,
    so a win can't come from a baseline configured to lose.
    """

    kind: Literal["vllm", "vllm-neuron"]
    image: _PinnedImage


class Researcher(_Record):
    """One coding agent: which agent, which Bedrock model, what it is responsible for, and
    what its sessions may spend on models, in USD."""

    agent: Literal["claude-code", "codex"]
    model: _Text
    instructions: _Text
    usd: _Usd


class CampaignDefinition(_Record):
    """What a campaign's owner writes: `campaign.yaml`, and the body that creates a campaign."""

    team: _TeamId
    name: _Name
    model: ModelRef
    goal: Goal
    workload: Workload
    hardware: Hardware
    engine: Engine
    researchers: list[Researcher] = []
    plugin: PluginChoice = "swiftarena"
    budget: Budget

    @model_validator(mode="after")
    def _engine_fits_the_hardware(self) -> Self:
        expected = {"nvidia": "vllm", "neuron": "vllm-neuron"}[self.hardware.kind]
        if self.engine.kind != expected:
            raise ValueError(f"engine.kind: {self.hardware.kind} hardware runs {expected}")
        return self

    def researcher_ids(self) -> list[ResearcherId]:
        """Each researcher's id, `researcher-<n>` in list order; frozen with the list at start."""
        return [ResearcherId(f"researcher-{n}") for n in range(1, len(self.researchers) + 1)]


class Campaign(CampaignDefinition):
    """A campaign: its definition, its id, and the evaluators' version that judges it.

    The fingerprint covers all but id, team, name, and budget, so changing the goal, the
    workload, the hardware, the engine, the researchers, the plugin, or the evaluator makes a
    new campaign.
    """

    id: _CampaignId
    evaluator: _Text

    def identity(self) -> dict[str, JsonValue]:
        """What the fingerprint hashes, by field."""
        return self.model_dump(mode="json", exclude={"id", "team", "name", "budget"})

    def fingerprint(self) -> str:
        """Stable hash of `identity`: a changed goal, workload, or engine makes a new campaign."""
        return _digest(self.identity())


class NoiseBar(_Record):
    """The baseline's throughput against itself on one device, from A/A runs: its capacity
    within the SLOs for a latency goal, or its peak for a throughput goal."""

    device_uuid: _Text
    value: NonNegativeFloat
    blocks: PositiveInt
    measured_at: AwareDatetime


class Baseline(_Record):
    """What every candidate on one target is compared with; its references are evaluator-only."""

    campaign: _CampaignId
    target: _TargetName
    engine: Engine
    engine_commit: _Commit
    noise: list[NoiseBar]
    profile: ArtifactRef
    references: ArtifactRef
    accuracy_noise: dict[str, NonNegativeFloat]
    fingerprint: _Text
    state: Literal["pending", "measuring", "ready", "failed"]

    @model_validator(mode="after")
    def _hides_the_references(self) -> Self:
        _require_audience("profile", self.profile, "campaign")
        _require_audience("references", self.references, "evaluator")
        return self


class PluginLoad(_Record):
    """What one session loaded from one plugin, and what its agent had no place for."""

    plugin: PluginRef
    loaded: list[str]
    skipped: list[str]


class Session(_Record):
    """One researcher run in the playground, with the token counts the gateway summed."""

    id: _SessionId
    campaign: _CampaignId
    researcher: _ResearcherId
    target: _TargetName
    task: _TaskId
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    device_seconds: NonNegativeFloat
    transcript: ArtifactRef | None
    plugins: list[PluginLoad]
    ended_because: Literal["done", "budget", "deadline", "cancelled", "preempted", "error"] | None


def _canonical_ops(ops: list[str]) -> list[str]:
    return sorted(set(ops))


_Ops = Annotated[list[_Text], AfterValidator(_canonical_ops)]


def _relative_path(path: str) -> str:
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{path!r} must be a relative path inside the engine tree")
    return path


class ConfigChange(_Record):
    """Flags and environment merged over the baseline's, and tuned files by path in the engine."""

    flags: dict[str, JsonValue] = {}
    env: dict[str, str] = {}
    files: dict[Annotated[str, AfterValidator(_relative_path)], ArtifactRef] = {}


class ConfigCandidate(_Record):
    """Serving flags, environment, or tuned kernel configurations; it must change something."""

    kind: Literal["config"]
    config: ConfigChange
    ops: _Ops = []

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if not (self.config.flags or self.config.env or self.config.files):
            raise ValueError("config: a configuration candidate must change a flag, env, or file")
        return self


class KernelCandidate(_Record):
    """A replacement for one or more ops, as a package with a vLLM plugin entry point."""

    kind: Literal["kernel"]
    ops: _Ops = Field(min_length=1)
    language: Literal["triton", "cuda", "nki"]
    package: ArtifactRef
    config: ConfigChange = ConfigChange()


class PatchCandidate(_Record):
    """A git diff against the engine's pinned source."""

    kind: Literal["patch"]
    diff: ArtifactRef
    ops: _Ops = []
    config: ConfigChange = ConfigChange()


Candidate = Annotated[
    ConfigCandidate | KernelCandidate | PatchCandidate, Field(discriminator="kind")
]


def candidate_fingerprint(candidate: Candidate) -> str:
    """Hash of the candidate's canonical JSON, artifact digests included."""
    return _digest(candidate.model_dump(mode="json"))


class InProgress(_Record):
    """An experiment at one stage of the ladder."""

    state: Literal["in_progress"]
    stage: Stage
    queued: bool


class Finished(_Record):
    """An experiment's outcome; a duplicate names its `original`."""

    state: Literal["finished"]
    outcome: Outcome
    rule: str | None
    original: _ExperimentId | None = None

    @model_validator(mode="after")
    def _duplicate_names_its_original(self) -> Self:
        if (self.outcome == "duplicate") != (self.original is not None):
            raise ValueError("original: set it exactly when the outcome is duplicate")
        return self


Status = Annotated[InProgress | Finished, Field(discriminator="state")]


class Experiment(_Record):
    """One submitted candidate and its status; `experiments/EXP-<n>/record.json`."""

    id: _ExperimentId
    campaign: _CampaignId
    researcher: _ResearcherId | None
    session: _SessionId | None
    parents: list[_ExperimentId]
    proposal: str
    candidate: Candidate
    fingerprint: _Text
    status: Status
    submitted_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.fingerprint != candidate_fingerprint(self.candidate):
            raise ValueError("fingerprint: it is not the candidate's fingerprint")
        if self.id in self.parents:
            raise ValueError("parents: an experiment can't be its own parent")
        if len(set(self.parents)) != len(self.parents):
            raise ValueError("parents: a parent is listed twice")
        return self


class RunEnvironment(_Record):
    """Where a stage ran: node, devices, driver, clocks and temperatures, and image digests."""

    node: _Text
    device_uuids: list[str]
    driver: _Text
    clocks_mhz: dict[str, tuple[int, int]]
    temperature_c: tuple[float, float]
    images: dict[str, _Digest]


class StageReport(_Record):
    """One stage's verdict on one target; researchers see `summary`, the evaluators see `detail`."""

    experiment: _ExperimentId
    target: _TargetName
    stage: Stage
    evaluator: _Text
    verdict: Verdict
    rule: str | None
    trust: Literal["inside", "outside"]
    summary: dict[str, JsonValue]
    detail: ArtifactRef
    environment: RunEnvironment | None
    inputs: _Text
    task: _TaskId

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _require_audience("detail", self.detail, "evaluator")
        if self.verdict == "fail" and not self.rule:
            raise ValueError("rule: a failing verdict names the rule the candidate broke")
        if self.verdict == "pass" and self.rule is not None:
            raise ValueError("rule: a passing verdict breaks no rule")
        return self


class Interval(_Record):
    """An estimate and its 95% interval."""

    estimate: float
    low: float
    high: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.low <= self.estimate <= self.high:
            raise ValueError("an interval needs low <= estimate <= high")
        return self


class LeaderboardEntry(_Record):
    """One verified result; results rank by `usd_per_million_tokens`, lowest first.

    `gain` is the relative improvement in throughput over the baseline: capacity within the
    SLOs for a latency goal, peak throughput for a throughput goal. Generated from reports;
    nobody writes one by hand.
    """

    campaign: _CampaignId
    experiment: _ExperimentId
    researcher: _ResearcherId | None
    gain: Interval
    output_tokens_per_s: Interval
    usd_per_million_tokens: Interval
    accuracy: dict[str, Interval]
    confirmed_on: Literal["second device", "same device"]
    rank: PositiveInt


class Finding(_Record):
    """One append-only notebook entry from a researcher, a person, or the evaluators."""

    id: _Text
    campaign: _CampaignId
    author: _Text
    title: _Text
    body: str
    cites: list[_ExperimentId]
    created_at: AwareDatetime


_EVIDENCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


class ReportKey(_Record):
    """One attempt's place in the bucket: its report in the campaign's shared tree, its evidence
    under the campaign's evaluator-only prefix."""

    campaign: _CampaignId
    experiment: _ExperimentId | Literal["campaign"]
    target: _TargetName
    stage: Stage | TaskKind
    task: _TaskId
    epoch: NonNegativeInt

    def _path(self) -> str:
        parts = (self.experiment, self.target, self.stage, self.task, self.epoch)
        return "/".join(str(part) for part in parts)

    def report(self) -> str:
        """`campaigns/<campaign>/results/.../report.json`, which everyone in the campaign reads."""
        return f"campaigns/{self.campaign}/results/{self._path()}/report.json"

    def evidence(self, name: str) -> str:
        """`evaluators/<campaign>/evidence/.../<name>`, which only the evaluators read."""
        if not _EVIDENCE_NAME.fullmatch(name):
            raise ValueError(f"{name!r} is not an evidence name such as 'samples.jsonl'")
        return f"evaluators/{self.campaign}/evidence/{self._path()}/{name}"

    @classmethod
    def parse(cls, key: str) -> Self:
        """The attempt a report key or an evidence key belongs to."""
        parts = key.split("/")
        if len(parts) == 9 and (parts[0], parts[2]) in {
            ("campaigns", "results"),
            ("evaluators", "evidence"),
        }:
            names = ("campaign", "experiment", "target", "stage", "task", "epoch")
            fields = dict(zip(names, [parts[1], *parts[3:8]], strict=True))
            try:
                parsed = cls.model_validate(fields)
            except ValidationError as error:
                raise ValueError(f"{key!r} is not a report or evidence key: {error}") from None
            if key == (parsed.report() if parts[0] == "campaigns" else parsed.evidence(parts[8])):
                return parsed
        raise ValueError(f"{key!r} is not a report or evidence key")
