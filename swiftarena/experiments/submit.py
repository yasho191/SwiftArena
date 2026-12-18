"""Submitting a candidate: a new experiment at `static`, or a duplicate of an earlier one."""

import re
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
    reasoning: str,
    registry: str,
    earlier: Iterable[Experiment],
    submitted_at: datetime,
    researcher: ResearcherId,
    session: SessionId | None = None,
    parents: Sequence[ExperimentId] = (),
) -> Experiment:
    """A new experiment queued at `static`, or a `duplicate` of an earlier one.

    The candidate runs the engine's image with other flags or environment, or an image in the
    campaign's repository in `registry` with the patches that build it.
    """
    known: dict[ExperimentId, Experiment] = {}
    for experiment in earlier:
        if experiment.campaign != campaign.id:
            raise CampaignError(
                f"earlier: {experiment.id} belongs to {experiment.campaign}, not {campaign.id}"
            )
        known[experiment.id] = experiment
    if experiment_id in known:
        raise CampaignError(f"id: {experiment_id} already exists in {campaign.id}")
    if researcher not in campaign.researcher_ids():
        raise CampaignError(f"researcher: {researcher} is not a researcher of {campaign.id}")
    unknown = [parent for parent in parents if parent not in known]
    if unknown:
        raise CampaignError(f"parents: {', '.join(unknown)} is not an experiment of {campaign.id}")
    _check_image(campaign, candidate, registry)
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
            reasoning=reasoning,
            candidate=candidate,
            fingerprint=fingerprint,
            status=status,
            submitted_at=submitted_at,
        )
    except ValidationError as error:
        raise CampaignError(f"{experiment_id}: {describe(error)}") from error


# A registry host, such as `123456789012.dkr.ecr.us-west-2.amazonaws.com`, with an optional port.
_REGISTRY = re.compile(
    r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:[0-9]{1,5})?"
)


def _check_image(campaign: Campaign, candidate: Candidate, registry: str) -> None:
    if not _REGISTRY.fullmatch(registry):
        raise CampaignError(f"registry: {registry!r} is not a registry host")
    repository = campaign.repository(registry)
    if candidate.image == campaign.engine.image:
        if candidate.patches:
            raise CampaignError("patches: a candidate with patches runs the image they build")
        if not (candidate.flags or candidate.env):
            raise CampaignError("candidate: the engine's image, unchanged, is the baseline")
    elif re.fullmatch(re.escape(repository) + r"@sha256:[0-9a-f]{64}", candidate.image):
        if not candidate.patches:
            raise CampaignError("patches: a pushed image needs the patches that build it")
    else:
        raise CampaignError(
            f"image: {candidate.image} is neither the engine's image nor one in {repository}"
        )


def _original_of(fingerprint: str, earlier: Iterable[Experiment]) -> ExperimentId | None:
    for experiment in earlier:
        if experiment.fingerprint != fingerprint:
            continue
        status = experiment.status
        if isinstance(status, Finished) and status.original is not None:
            return status.original
        return experiment.id
    return None
