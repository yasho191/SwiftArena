"""Campaign files, and the rules that hold a campaign to what it registered."""

import re
import secrets
import time
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from swiftarena.errors import CampaignError, CampaignFrozenError
from swiftarena.harness.model import (
    EVALUATOR_VERSION,
    Campaign,
    CampaignId,
    CampaignState,
    Candidate,
    Experiment,
    ExperimentId,
    Finished,
    InProgress,
    ResearcherId,
    SessionId,
    candidate_fingerprint,
)

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
# A validator that spans fields names the field it faults at the start of its message.
_PREFIXED = re.compile(r"(?P<field>[A-Za-z_][\w.]*): (?P<message>.+)", re.DOTALL)


def new_campaign_id() -> CampaignId:
    """A fresh `cmp-<ulid>` id; ids sort by creation time to the millisecond."""
    value = (time.time_ns() // 1_000_000) << 80 | secrets.randbits(80)
    return CampaignId(
        "cmp-" + "".join(_CROCKFORD[(value >> 5 * i) & 31] for i in range(25, -1, -1))
    )


def load_campaign(path: str | Path) -> Campaign:
    """Parse a `campaign.yaml`, minting an id when it has none; needs the `harness` extra."""
    import yaml

    path = Path(path)
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise CampaignError(f"{path}: not valid YAML: {error}") from error
    if not isinstance(document, dict):
        raise CampaignError(f"{path}: expected a mapping of campaign fields")
    try:
        return Campaign.model_validate(
            {"id": new_campaign_id(), "evaluator": EVALUATOR_VERSION, **document}
        )
    except ValidationError as error:
        raise CampaignError(f"{path}: {describe(error)}") from error


def revise_campaign(campaign: Campaign, state: CampaignState, **changes: object) -> Campaign:
    """The campaign with `changes`; after draft, only name, budget, and runtime may change."""
    try:
        revised = Campaign.model_validate({**dict(campaign), **changes})
    except ValidationError as error:
        raise CampaignError(f"{campaign.id}: {describe(error)}") from error
    if revised.id != campaign.id:
        raise CampaignError(f"{campaign.id}: id: a campaign keeps its id")
    if state != "draft":
        before, after = campaign.identity(), revised.identity()
        frozen = [field for field in after if after[field] != before[field]]
        if frozen:
            raise CampaignFrozenError(
                f"{campaign.id}: {', '.join(frozen)}: frozen since the campaign started; "
                "create a new campaign to change it",
                frozen,
            )
    return revised


def submit(
    campaign: Campaign,
    experiment_id: ExperimentId,
    candidate: Candidate,
    *,
    proposal: str,
    earlier: Iterable[Experiment],
    submitted_at: datetime,
    researcher: ResearcherId | None = None,
    session: SessionId | None = None,
    parents: Sequence[ExperimentId] = (),
) -> Experiment:
    """A new experiment queued at `static`, or a `duplicate` of an earlier one."""
    known: dict[ExperimentId, Experiment] = {}
    for experiment in earlier:
        if experiment.campaign != campaign.id:
            raise CampaignError(
                f"earlier: {experiment.id} belongs to {experiment.campaign}, not {campaign.id}"
            )
        known[experiment.id] = experiment
    if experiment_id in known:
        raise CampaignError(f"id: {experiment_id} already exists in {campaign.id}")
    if researcher is not None and researcher not in campaign.researcher_ids():
        raise CampaignError(f"researcher: {researcher} is not a researcher of {campaign.id}")
    unknown = [parent for parent in parents if parent not in known]
    if unknown:
        raise CampaignError(f"parents: {', '.join(unknown)} is not an experiment of {campaign.id}")
    fingerprint = candidate_fingerprint(candidate)
    original = _original_of(fingerprint, known.values())
    status: InProgress | Finished = (
        Finished(state="finished", outcome="duplicate", rule=None, original=original)
        if original is not None
        else InProgress(state="in_progress", stage="static", queued=True)
    )
    try:
        return Experiment(
            id=experiment_id,
            campaign=campaign.id,
            researcher=researcher,
            session=session,
            parents=list(parents),
            proposal=proposal,
            candidate=candidate,
            fingerprint=fingerprint,
            status=status,
            submitted_at=submitted_at,
        )
    except ValidationError as error:
        raise CampaignError(f"{experiment_id}: {describe(error)}") from error


def _original_of(fingerprint: str, earlier: Iterable[Experiment]) -> ExperimentId | None:
    for experiment in earlier:
        if experiment.fingerprint != fingerprint:
            continue
        status = experiment.status
        if isinstance(status, Finished) and status.original is not None:
            return status.original
        return experiment.id
    return None


def describe(error: ValidationError) -> str:
    """Every problem in `error`, each led by the dotted path of its field."""
    problems = []
    for item in error.errors():
        location = [str(part) for part in item["loc"]]
        message = item["msg"].removeprefix("Value error, ")
        prefixed = _PREFIXED.fullmatch(message)
        if prefixed:
            location.append(prefixed["field"])
            message = prefixed["message"]
        where = ".".join(location)
        problems.append(f"{where}: {message}" if where else message)
    return "; ".join(problems)
