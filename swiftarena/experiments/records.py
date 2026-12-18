"""Experiments: the candidates researchers submit, and where each one stands."""

from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    JsonValue,
    model_validator,
)

from swiftarena.artifacts.records import ArtifactRef
from swiftarena.records import (
    CampaignIdField,
    ExperimentIdField,
    Record,
    ResearcherIdField,
    SessionIdField,
    Stage,
    TextField,
    digest_of,
)

Outcome = Literal[
    "duplicate", "rejected", "no_gain", "held", "verified", "errored", "cancelled", "promoted"
]


def _canonical_ops(ops: list[str]) -> list[str]:
    return sorted(set(ops))


_Ops = Annotated[list[TextField], AfterValidator(_canonical_ops)]


def _relative_path(path: str) -> str:
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{path!r} must be a relative path inside the engine tree")
    return path


class ConfigChange(Record):
    """Flags and environment merged over the baseline's, and tuned files by path in the engine."""

    flags: dict[str, JsonValue] = {}
    env: dict[str, str] = {}
    files: dict[Annotated[str, AfterValidator(_relative_path)], ArtifactRef] = {}


class ConfigCandidate(Record):
    """Serving flags, environment, or tuned kernel configurations; it must change something."""

    kind: Literal["config"]
    config: ConfigChange
    ops: _Ops = []

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if not (self.config.flags or self.config.env or self.config.files):
            raise ValueError("config: a configuration candidate must change a flag, env, or file")
        return self


class KernelCandidate(Record):
    """A replacement for one or more ops, as a package with a vLLM plugin entry point."""

    kind: Literal["kernel"]
    ops: _Ops = Field(min_length=1)
    language: Literal["triton", "cuda", "nki"]
    package: ArtifactRef
    config: ConfigChange = ConfigChange()


class PatchCandidate(Record):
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
    return digest_of(candidate.model_dump(mode="json"))


class InProgress(Record):
    """An experiment at one stage of the ladder."""

    state: Literal["in_progress"]
    stage: Stage
    queued: bool


class Finished(Record):
    """An experiment's outcome; a duplicate names its `original`."""

    state: Literal["finished"]
    outcome: Outcome
    rule: str | None
    original: ExperimentIdField | None = None

    @model_validator(mode="after")
    def _duplicate_names_its_original(self) -> Self:
        if (self.outcome == "duplicate") != (self.original is not None):
            raise ValueError("original: set it exactly when the outcome is duplicate")
        return self


Status = Annotated[InProgress | Finished, Field(discriminator="state")]


class Experiment(Record):
    """One submitted candidate and its status; `experiments/EXP-<n>/record.json`."""

    id: ExperimentIdField
    campaign: CampaignIdField
    researcher: ResearcherIdField | None
    session: SessionIdField | None
    parents: list[ExperimentIdField]
    proposal: str
    candidate: Candidate
    fingerprint: TextField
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
