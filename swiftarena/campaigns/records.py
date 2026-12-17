"""A campaign: what its owner defines, and the campaign the platform runs."""

from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    Field,
    JsonValue,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from swiftarena.evaluators import rules
from swiftarena.records import (
    CampaignIdField,
    CommitField,
    ExperimentIdField,
    HfRepoField,
    NameField,
    Record,
    ResearcherId,
    TeamIdField,
    TextField,
    digest_of,
)
from swiftarena.researchers.records import PluginChoice, Researcher
from swiftarena.targets.records import Engine, Hardware

# The constrained form of a campaign's name, for schemas that reuse the records' rules.
CampaignName = NameField


LatencyMetric = Literal["ttft_p50_ms", "ttft_p99_ms", "itl_p50_ms", "itl_p99_ms", "latency_p99_ms"]


class ModelRef(Record):
    """A Hugging Face model at a pinned commit, served in the precision its weights use."""

    repo: HfRepoField
    revision: CommitField


DEFAULT_CONCURRENCIES = (1, 2, 4, 8, 16, 32, 64, 128, 256)


_Concurrencies = Annotated[list[PositiveInt], Field(min_length=2)]


def _default_levels() -> list[int]:
    return list(DEFAULT_CONCURRENCIES)


def _rising(levels: list[int]) -> list[int]:
    if levels != sorted(set(levels)):
        raise ValueError("list each level once, lowest first")
    return levels


class LatencyGoal(Record):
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


class ThroughputGoal(Record):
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


class Workload(Record):
    """The shape of every request: fixed input and output lengths, from seeded prompts.

    The load is not part of it: the goal's SLO decides it. Each load point runs
    `warmup_requests`, which no measurement uses, then `requests_per_point`, so latency
    percentiles have the same precision at every load. AIPerf generates the prompts from
    `seed`, so both sides get the same ones.
    """

    input_tokens: PositiveInt
    output_tokens: PositiveInt
    seed: NonNegativeInt = 0
    warmup_requests: NonNegativeInt = 100
    requests_per_point: Annotated[int, Field(ge=100)] = 1000


class Budget(Record):
    """The campaign's device hours on its target, and its deadline.

    Model spend has no campaign total: each researcher has its own cap, in USD.
    """

    device_hours: NonNegativeFloat
    deadline: AwareDatetime | None = None


CampaignState = Literal[
    "draft", "baselining", "running", "paused", "stopping", "stopped", "finished"
]


class CampaignDefinition(Record):
    """What a campaign's owner writes: `campaign.yaml`, and the body that creates a campaign."""

    team: TeamIdField
    name: NameField
    model: ModelRef
    goal: Goal
    workload: Workload
    hardware: Hardware
    engine: Engine
    researchers: list[Researcher] = []
    plugin: PluginChoice = "swiftarena"
    evaluator: TextField = Field(
        default=rules.EVALUATOR_VERSION,
        description="The version of the evaluators' rulebook that judges the campaign.",
    )
    budget: Budget

    @field_validator("evaluator")
    @classmethod
    def _evaluator_has_a_rulebook(cls, version: str) -> str:
        if version not in rules.RULES:
            raise ValueError(f"no evaluator version {version!r}; known: {', '.join(rules.RULES)}")
        return version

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
    """A campaign: its definition and its id.

    The fingerprint covers all but id, team, name, and budget, so changing the goal, the
    workload, the hardware, the engine, the researchers, the plugin, or the evaluator makes a
    new campaign.
    """

    id: CampaignIdField

    def identity(self) -> dict[str, JsonValue]:
        """What the fingerprint hashes, by field."""
        return self.model_dump(mode="json", exclude={"id", "team", "name", "budget"})

    def fingerprint(self) -> str:
        """Stable hash of `identity`: a changed goal, workload, or engine makes a new campaign."""
        return digest_of(self.identity())


class Finding(Record):
    """One append-only notebook entry from a researcher, a person, or the evaluators."""

    id: TextField
    campaign: CampaignIdField
    author: TextField
    title: TextField
    body: str
    cites: list[ExperimentIdField]
    created_at: AwareDatetime
