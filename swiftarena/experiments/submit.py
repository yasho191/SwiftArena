"""Submitting a candidate: a new experiment at `static`, or a duplicate of an earlier one."""

from collections.abc import Iterable, Sequence
from datetime import datetime

from pydantic import ValidationError

from swiftarena.campaigns.campaign import describe
from swiftarena.campaigns.records import Campaign
from swiftarena.errors import CampaignError
from swiftarena.experiments.records import (
    Candidate,
    Experiment,
    Finished,
    InProgress,
    candidate_fingerprint,
)
from swiftarena.records import ExperimentId, ResearcherId, SessionId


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
