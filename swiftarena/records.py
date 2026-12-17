"""What every record shares: the base, the ids, and their constrained forms."""

import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from typing import Annotated, Literal, NewType

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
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
NameField = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]


CampaignIdField = Annotated[CampaignId, Field(pattern=r"^cmp-[0-9A-HJKMNP-TV-Z]{26}$")]


ExperimentIdField = Annotated[ExperimentId, Field(pattern=r"^EXP-[1-9][0-9]*$")]


ResearcherIdField = Annotated[ResearcherId, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]


SessionIdField = Annotated[SessionId, Field(min_length=1)]


TaskIdField = Annotated[TaskId, Field(pattern=r"^[0-9a-f]{64}$")]


TargetNameField = Annotated[TargetName, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]


TeamIdField = Annotated[TeamId, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]


DigestField = Annotated[Digest, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


CommitField = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


RevisionField = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|sha256:[0-9a-f]{64})$")]


PinnedImageField = Annotated[str, Field(pattern=r"^[^@\s]+@sha256:[0-9a-f]{64}$")]


TextField = Annotated[str, Field(min_length=1)]


HfRepoField = Annotated[str, Field(pattern=r"^[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*$")]


UsdField = Annotated[Decimal, Field(ge=0, decimal_places=6)]


Stage = Literal[
    "static", "correctness", "micro", "integration", "e2e", "attribution", "confirm", "promotion"
]


TaskKind = Literal[
    "session", "static", "kernel", "integration", "e2e", "confirm", "aa", "baseline", "stage-data"
]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def repeated(names: Iterable[str]) -> str:
    return ", ".join(sorted(name for name, count in Counter(names).items() if count > 1))


def digest_of(value: JsonValue) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
