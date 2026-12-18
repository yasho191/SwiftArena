"""Experiments: the candidates researchers submit, their reasoning, and where each one stands."""

from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    JsonValue,
    PositiveInt,
    model_validator,
)

from swiftarena.records import (
    CampaignIdField,
    DigestField,
    ExperimentIdField,
    PinnedImageField,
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


# `0001-fuse-rmsnorm.patch`: as `git format-patch` numbers a series.
_PATCH_NAME = r"^[0-9]{4}-[a-z0-9][a-z0-9._-]{0,95}\.patch$"


class PatchFile(Record):
    """One patch of a candidate's series; `experiments/EXP-<n>/patches/<name>`."""

    name: Annotated[str, Field(pattern=_PATCH_NAME)]
    digest: DigestField
    size: PositiveInt


class Candidate(Record):
    """What an experiment runs: an image, and the flags and environment it serves with.

    The image is the engine's own, for a candidate that changes only flags or environment, or
    one its researcher pushed to the campaign's repository. A pushed image comes with its
    patches: the series that, applied in order to the engine's pinned source, ancestors'
    patches included, builds it. Other researchers read the series and build on it.
    """

    image: PinnedImageField
    flags: dict[str, JsonValue] = {}
    env: dict[str, str] = {}
    patches: list[PatchFile] = []
    ops: _Ops = []

    @model_validator(mode="after")
    def _patches_in_order(self) -> Self:
        names = [patch.name for patch in self.patches]
        if names != sorted(set(names)):
            raise ValueError("patches: list each patch once, in the order it applies")
        return self


def candidate_fingerprint(candidate: Candidate) -> str:
    """Hash of the candidate's canonical JSON, the image and patch digests included."""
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
    """One submitted candidate, why its researcher expects it to win, and its status;
    `experiments/EXP-<n>/record.json`, beside `reasoning.md` and `patches/`."""

    id: ExperimentIdField
    campaign: CampaignIdField
    researcher: ResearcherIdField
    session: SessionIdField | None
    parents: list[ExperimentIdField]
    reasoning: TextField
    candidate: Candidate
    fingerprint: TextField
    status: Status
    submitted_at: AwareDatetime

    def key(self, name: str) -> str:
        """Where one of the experiment's files lives in its campaign's shared tree."""
        return f"campaigns/{self.campaign}/experiments/{self.id}/{name}"

    def reasoning_key(self) -> str:
        return self.key("reasoning.md")

    def patch_keys(self) -> list[str]:
        return [self.key(f"patches/{patch.name}") for patch in self.candidate.patches]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.fingerprint != candidate_fingerprint(self.candidate):
            raise ValueError("fingerprint: it is not the candidate's fingerprint")
        if self.id in self.parents:
            raise ValueError("parents: an experiment can't be its own parent")
        if len(set(self.parents)) != len(self.parents):
            raise ValueError("parents: a parent is listed twice")
        return self
