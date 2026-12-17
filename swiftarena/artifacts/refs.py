"""A reference to one object in the artifact store, and who may read it."""

from typing import Literal

from pydantic import (
    NonNegativeInt,
)

from swiftarena.records import DigestField, Record, TextField

Audience = Literal["campaign", "evaluator"]


class ArtifactRef(Record):
    """One object in the artifact store, addressed by its content digest."""

    digest: DigestField
    size: NonNegativeInt
    media_type: TextField
    audience: Audience
    key: str | None = None


def require_audience(field: str, ref: ArtifactRef | None, audience: Audience) -> None:
    if ref is not None and ref.audience != audience:
        raise ValueError(f"{field}: the audience must be {audience!r}, not {ref.audience!r}")
