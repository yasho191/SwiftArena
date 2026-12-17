"""The harness records: campaigns, baselines, sessions, candidates, experiments, and reports."""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable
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

from swiftarena.components import ComponentSpec

CampaignId = NewType("CampaignId", str)
ExperimentId = NewType("ExperimentId", str)
ResearcherId = NewType("ResearcherId", str)
SessionId = NewType("SessionId", str)
TaskId = NewType("TaskId", str)
TargetName = NewType("TargetName", str)
Digest = NewType("Digest", str)

# Names that become S3 key segments or file names are kept to a safe alphabet.
_Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
_CampaignId = Annotated[CampaignId, Field(pattern=r"^cmp-[0-9A-HJKMNP-TV-Z]{26}$")]
_ExperimentId = Annotated[ExperimentId, Field(pattern=r"^EXP-[1-9][0-9]*$")]
_ResearcherId = Annotated[ResearcherId, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
_SessionId = Annotated[SessionId, Field(min_length=1)]
_TaskId = Annotated[TaskId, Field(pattern=r"^[0-9a-f]{64}$")]
_TargetName = Annotated[TargetName, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
_Digest = Annotated[Digest, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
_Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
_Revision = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|sha256:[0-9a-f]{64})$")]
_PinnedImage = Annotated[str, Field(pattern=r"^[^@\s]+@sha256:[0-9a-f]{64}$")]
_Text = Annotated[str, Field(min_length=1)]

Audience = Literal["campaign", "evaluator"]
MetricName = Literal[
    "output_tokens_per_s",
    "requests_per_s",
    "goodput_requests_per_s",
    "ttft_p50_ms",
    "ttft_p99_ms",
    "itl_p50_ms",
    "itl_p99_ms",
]
CampaignState = Literal["draft", "baselining", "running", "stopping", "stopped", "finished"]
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
    """A Hugging Face model at a pinned commit."""

    repo: _Text
    revision: _Commit
    dtype: Literal["bfloat16", "float16"]


class DatasetRef(_Record):
    """One dataset, pinned to a commit or a digest, with its license."""

    name: _Name
    source: Literal["catalog", "huggingface", "upload"]
    uri: _Text
    revision: _Revision
    license: _Text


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
    """An accuracy eval through AIPerf: `lossless` matches the baseline, `bounded` allows a drop."""

    dataset: DatasetRef
    benchmark: _Text
    mode: Literal["lossless", "bounded"] = "lossless"
    max_drop: NonNegativeFloat = Field(default=0.0, lt=1.0)
    split: Split | None = None

    @model_validator(mode="after")
    def _margin_fits_the_mode(self) -> Self:
        if self.mode == "lossless" and self.max_drop != 0:
            raise ValueError("max_drop: a lossless eval allows no drop; use mode bounded")
        if self.mode == "bounded" and self.max_drop == 0:
            raise ValueError("max_drop: a bounded eval needs a margin above 0")
        return self


class Goal(_Record):
    """What a campaign optimizes, registered before any candidate runs and frozen at start."""

    workload: _Name
    metric: MetricName
    min_effect: PositiveFloat
    guardrails: dict[MetricName, NonNegativeFloat]
    slos: dict[str, PositiveFloat] = {}
    accuracy: list[AccuracyEval]
    max_blocks: PositiveInt = 8

    @field_validator("accuracy")
    @classmethod
    def _evals_are_distinct(cls, evals: list[AccuracyEval]) -> list[AccuracyEval]:
        if repeated := _repeated(entry.dataset.name for entry in evals):
            raise ValueError(f"more than one eval on {repeated}")
        return evals


class SyntheticTraffic(_Record):
    """AIPerf's synthetic prompts at Poisson arrivals, seeded the same for both sides."""

    input_tokens: PositiveInt
    output_tokens: PositiveInt
    request_rate: PositiveFloat
    seed: NonNegativeInt


class Workload(_Record):
    """A request trace that AIPerf replays, or synthetic traffic: exactly one of the two."""

    name: _Name
    dataset: DatasetRef | None = None
    trace_format: Literal["mooncake_trace", "bailian_trace", "burst_gpt_trace"] | None = None
    synthetic: SyntheticTraffic | None = None
    time_scale: PositiveFloat = 1.0
    warmup_s: NonNegativeFloat
    duration_s: PositiveFloat

    @model_validator(mode="after")
    def _one_source_of_traffic(self) -> Self:
        trace = self.dataset is not None or self.trace_format is not None
        if trace == (self.synthetic is not None):
            raise ValueError("set either dataset and trace_format, or synthetic")
        if trace and (self.dataset is None or self.trace_format is None):
            raise ValueError("a trace needs both dataset and trace_format")
        return self


class ResearcherBudget(_Record):
    """One researcher's share of the campaign's budget."""

    device_hours: dict[_TargetName, NonNegativeFloat]
    tokens: NonNegativeInt
    sessions_at_once: PositiveInt = 1


class Budget(_Record):
    """Device hours per target and model tokens for the whole campaign."""

    device_hours: dict[_TargetName, NonNegativeFloat]
    tokens: NonNegativeInt
    per_researcher: dict[_ResearcherId, ResearcherBudget] = {}
    deadline: AwareDatetime | None = None


class PluginRef(_Record):
    """One pushed plugin, pinned by the digest of its tarball."""

    name: _Name
    digest: _Digest


class EngineSpec(_Record):
    """Everything that decides how the engine runs; the image is pinned by digest."""

    kind: Literal["vllm", "vllm-neuron"]
    image: _PinnedImage
    source: _Commit
    flags: dict[str, JsonValue]
    env: dict[str, str] = {}


class TargetParams(BaseModel):
    """The parameters every target spec carries; a target kind may add its own."""

    model_config = ConfigDict(frozen=True, extra="allow")

    name: _TargetName
    device: _Text
    devices: PositiveInt
    engine: EngineSpec


def _check_target(spec: ComponentSpec) -> ComponentSpec:
    try:
        TargetParams.model_validate(spec.params)
    except ValidationError as error:
        problems = [
            f"params.{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        ]
        raise ValueError("; ".join(problems)) from None
    return spec


class Campaign(_Record):
    """A campaign: `campaign.yaml` and its id; the fingerprint covers all but id, name, budget."""

    id: _CampaignId
    name: _Name
    model: ModelRef
    goal: Goal
    workloads: list[Workload] = Field(min_length=1)
    targets: list[Annotated[ComponentSpec, AfterValidator(_check_target)]] = Field(min_length=1)
    researchers: dict[_ResearcherId, ComponentSpec]
    plugins: list[PluginRef] = []
    harness_plugin: bool | None = None
    budget: Budget
    protocol: _Text

    def target_names(self) -> list[TargetName]:
        """The targets' names, in file order."""
        return [TargetName(str(spec.params["name"])) for spec in self.targets]

    def identity(self) -> dict[str, JsonValue]:
        """What the fingerprint hashes, by field; specs leave out their `runtime`."""
        identity = self.model_dump(
            mode="json", exclude={"id", "name", "budget", "targets", "researchers"}
        )
        identity["targets"] = sorted(spec.fingerprint() for spec in self.targets)
        identity["researchers"] = {
            name: spec.fingerprint() for name, spec in self.researchers.items()
        }
        return identity

    def fingerprint(self) -> str:
        """Stable hash of `identity`: a changed goal, workload, or target makes a new campaign."""
        return _digest(self.identity())

    @model_validator(mode="after")
    def _names_agree(self) -> Self:
        targets = self.target_names()
        if repeated := _repeated(targets):
            raise ValueError(f"targets: more than one target is named {repeated}")
        workloads = [workload.name for workload in self.workloads]
        if repeated := _repeated(workloads):
            raise ValueError(f"workloads: more than one workload is named {repeated}")
        if self.goal.workload not in workloads:
            raise ValueError(
                f"goal.workload: {self.goal.workload!r} is not one of the workloads "
                f"({', '.join(workloads)})"
            )
        unbudgeted = sorted(set(targets) - self.budget.device_hours.keys())
        if unbudgeted:
            raise ValueError(f"budget.device_hours: no budget for {', '.join(unbudgeted)}")
        _refuse_unknown("budget.device_hours", self.budget.device_hours, targets, "target")
        _refuse_unknown(
            "budget.per_researcher", self.budget.per_researcher, self.researchers, "researcher"
        )
        for researcher, share in self.budget.per_researcher.items():
            field = f"budget.per_researcher.{researcher}.device_hours"
            _refuse_unknown(field, share.device_hours, targets, "target")
        return self


def _refuse_unknown(field: str, keys: Iterable[str], known: Iterable[str], kind: str) -> None:
    unknown = sorted(set(keys) - set(known))
    if unknown:
        raise ValueError(f"{field}: {', '.join(unknown)} is not a {kind} of this campaign")


class NoiseBar(_Record):
    """The baseline's spread against itself on one device and metric, from A/A runs."""

    device_uuid: _Text
    metric: MetricName
    value: NonNegativeFloat
    blocks: PositiveInt
    measured_at: AwareDatetime


class Baseline(_Record):
    """What every candidate on one target is compared with; its references are evaluator-only."""

    campaign: _CampaignId
    target: _TargetName
    engine: EngineSpec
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
    """An experiment on one target, at one stage of the ladder."""

    state: Literal["in_progress"]
    stage: Stage
    queued: bool


class Finished(_Record):
    """An experiment's outcome on one target; a duplicate names its `original`."""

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
    """One submitted candidate and its status per target; `experiments/EXP-<n>/record.json`."""

    id: _ExperimentId
    campaign: _CampaignId
    researcher: _ResearcherId | None
    session: _SessionId | None
    parents: list[_ExperimentId]
    proposal: str
    candidate: Candidate
    fingerprint: _Text
    status: dict[_TargetName, Status] = Field(min_length=1)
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
    protocol: _Text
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
    """One verified result, generated from reports; nobody writes one by hand."""

    campaign: _CampaignId
    target: _TargetName
    workload: _Name
    experiment: _ExperimentId
    researcher: _ResearcherId | None
    gain: Interval
    guardrails: dict[MetricName, Interval]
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
