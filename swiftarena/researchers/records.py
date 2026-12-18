"""Researchers: the agents a campaign runs, their plugins, and their sessions."""

from typing import Literal

from pydantic import (
    NonNegativeFloat,
    NonNegativeInt,
)

from swiftarena.artifacts.records import ArtifactRef
from swiftarena.records import (
    CampaignIdField,
    DigestField,
    NameField,
    Record,
    ResearcherIdField,
    SessionIdField,
    TargetNameField,
    TaskIdField,
    TextField,
    UsdField,
)


class PluginRef(Record):
    """One pushed plugin, pinned by the digest of its tarball."""

    name: NameField
    digest: DigestField


PluginChoice = PluginRef | Literal["swiftarena", "none"]


class Researcher(Record):
    """One coding agent: which agent, which Bedrock model, what it is responsible for, and
    what its sessions may spend on models, in USD."""

    agent: Literal["claude-code", "codex"]
    model: TextField
    instructions: TextField
    usd: UsdField


class PluginLoad(Record):
    """What one session loaded from one plugin, and what its agent had no place for."""

    plugin: PluginRef
    loaded: list[str]
    skipped: list[str]


class Session(Record):
    """One researcher run in the playground, with the token counts the gateway summed."""

    id: SessionIdField
    campaign: CampaignIdField
    researcher: ResearcherIdField
    target: TargetNameField
    task: TaskIdField
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    device_seconds: NonNegativeFloat
    transcript: ArtifactRef | None
    plugins: list[PluginLoad]
    ended_because: Literal["done", "budget", "deadline", "cancelled", "preempted", "error"] | None
