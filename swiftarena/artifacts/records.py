"""Artifact records: a reference to one stored object and who may read it, and where one
attempt's report and evidence live in the bucket."""

import re
from typing import Literal, Self

from pydantic import NonNegativeInt, ValidationError

from swiftarena.records import (
    CampaignIdField,
    DigestField,
    ExperimentIdField,
    Record,
    Stage,
    TargetNameField,
    TaskIdField,
    TaskKind,
    TextField,
)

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


_EVIDENCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


class ReportKey(Record):
    """One attempt's place in the bucket: its report in the campaign's shared tree, its evidence
    under the campaign's evaluator-only prefix."""

    campaign: CampaignIdField
    experiment: ExperimentIdField | Literal["campaign"]
    target: TargetNameField
    stage: Stage | TaskKind
    task: TaskIdField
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
