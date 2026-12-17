"""The campaign resource: what a client sends to create and change one, and what it reads."""

from typing import Any, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    model_validator,
)

from swiftarena.campaigns.records import (
    Budget,
    CampaignDefinition,
    CampaignName,
    CampaignState,
    Goal,
    ModelRef,
    Workload,
)
from swiftarena.evaluators.rules import AccuracyBenchmark
from swiftarena.records import CampaignId, TeamId
from swiftarena.researchers.records import PluginChoice, Researcher
from swiftarena.targets.records import AcceleratorType, Engine, Hardware


class CampaignCreate(CampaignDefinition):
    """The body that creates a campaign: `campaign.yaml`. Unknown fields are refused."""


class CampaignUpdate(BaseModel):
    """The body of `PATCH /v1/campaigns/{id}`: each field given replaces that field whole.

    Once a campaign leaves draft, only `name` and `budget` may change. A field left out keeps
    its value; an explicit null is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: CampaignName | None = None
    model: ModelRef | None = None
    goal: Goal | None = None
    workload: Workload | None = None
    hardware: Hardware | None = None
    engine: Engine | None = None
    researchers: list[Researcher] | None = None
    plugin: PluginChoice | None = None
    evaluator: AccuracyBenchmark | None = None
    budget: Budget | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> Self:
        nulls = sorted(name for name in self.model_fields_set if getattr(self, name) is None)
        if nulls:
            raise ValueError(f"{', '.join(nulls)}: send a value, or leave the field out to keep it")
        return self

    def changes(self) -> dict[str, Any]:
        """The fields this update sets, by name."""
        return {name: getattr(self, name) for name in self.model_fields_set}


class Campaign(CampaignDefinition):
    """A campaign as the API returns it: its definition and the server's own fields."""

    id: CampaignId
    state: CampaignState
    evaluator: AccuracyBenchmark = Field(
        description="The AIPerf accuracy benchmark every candidate runs; frozen at start."
    )
    fingerprint: str = Field(description="Hash of all but id, team, name, and budget.")
    revision: NonNegativeInt = Field(description="Raised by every accepted change; the ETag.")
    created_at: AwareDatetime
    updated_at: AwareDatetime
    started_at: AwareDatetime | None


class CampaignSummary(BaseModel):
    """One campaign in a list."""

    model_config = ConfigDict(frozen=True)

    id: CampaignId
    team: TeamId
    name: str
    state: CampaignState
    accelerator: AcceleratorType
    created_at: AwareDatetime
    started_at: AwareDatetime | None
